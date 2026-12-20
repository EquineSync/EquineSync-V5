"""The seed sends nothing: no mail, no text, no push, no call to any outside service.

These tests prove the guard a seed run works inside. The proof that a whole seed run leaves nothing sent is with
the seed's own tests.
"""
from __future__ import annotations

import asyncio
import logging
import smtplib
import urllib.request

import httpx
import httpx2
import pytest
import urllib3

from scripts.sample_barn import sends

# A closed port on this machine: were a request ever let through, it would be refused by the machine, not sent
# anywhere.
NOWHERE = "http://127.0.0.1:9/never"


# ---- outside services are blanked before the app is loaded --------------------------------------------------

def test_outside_service_settings_are_blanked_and_only_named():
    env = {
        "RESEND_API_KEY": "re_not_a_real_key", "TWILIO_AUTH_TOKEN": "not-a-real-token", "TWILIO_SMS_ENABLED": "true",
        "FCM_SERVICE_ACCOUNT_FILE": "/not/a/real/file.json", "OPENAI_API_KEY": "sk-not-a-real-key",
        "STRIPE_API_KEY": "sk_test_not_a_real_key", "STRIPE_WEBHOOK_SECRET": "whsec_not_real",
        "SENTRY_DSN": "https://not-real.example/1", "GOOGLE_APPLICATION_CREDENTIALS": "/not/real.json",
        "MONGO_URL": "mongodb://localhost:27017", "DB_NAME": "equinesync_local", "JWT_SECRET": "kept",
        "STORAGE_BUCKET": "kept-too",
    }
    blanked = sends.quiet_environment(env)
    assert blanked == sorted(["RESEND_API_KEY", "TWILIO_AUTH_TOKEN", "TWILIO_SMS_ENABLED", "FCM_SERVICE_ACCOUNT_FILE",
                              "OPENAI_API_KEY", "STRIPE_API_KEY", "STRIPE_WEBHOOK_SECRET", "SENTRY_DSN",
                              "GOOGLE_APPLICATION_CREDENTIALS"])
    for name in blanked:
        assert env[name] == ""
    assert (env["MONGO_URL"], env["DB_NAME"], env["JWT_SECRET"], env["STORAGE_BUCKET"]) == (
        "mongodb://localhost:27017", "equinesync_local", "kept", "kept-too")
    assert not any("not" in name.lower() for name in blanked), "names only, never a value"


def test_a_blank_setting_cannot_be_filled_in_later_by_the_settings_file(tmp_path):
    """The app reads its settings file without replacing a value that is already set, a blank one included."""
    from dotenv import load_dotenv

    env = {}
    sends.quiet_environment(env)
    assert env["RESEND_API_KEY"] == "" and env["STRIPE_API_KEY"] == "" and env["TWILIO_SMS_ENABLED"] == ""
    assert env["ANTHROPIC_API_KEY"] == ""   # the AI assistant's key (.env.example names it)

    settings_file = tmp_path / ".env"
    settings_file.write_text("RESEND_API_KEY=re_from_the_file\nSAMPLE_UNRELATED=from_the_file\n", encoding="utf-8")
    import os
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("RESEND_API_KEY", "")
        patch.delenv("SAMPLE_UNRELATED", raising=False)
        load_dotenv(settings_file)
        assert os.environ["RESEND_API_KEY"] == ""
        assert os.environ.pop("SAMPLE_UNRELATED") == "from_the_file"


# ---- nothing leaves the process ----------------------------------------------------------------------------

def _attempts():
    def with_httpx():
        with httpx.Client() as client:
            client.post(NOWHERE, json={"to": "nobody"})

    def with_async_httpx():
        async def go():
            async with httpx.AsyncClient() as client:
                await client.post(NOWHERE, json={"to": "nobody"})
        asyncio.run(go())

    def with_httpx2():
        with httpx2.Client() as client:
            client.post(NOWHERE, json={"to": "nobody"})

    def with_async_httpx2():
        async def go():
            async with httpx2.AsyncClient() as client:
                await client.post(NOWHERE, json={"to": "nobody"})
        asyncio.run(go())

    def with_urllib3():
        urllib3.PoolManager().request("POST", NOWHERE, body=b"{}", timeout=2)

    def with_urllib():
        urllib.request.urlopen(NOWHERE, timeout=2)

    def with_smtp():
        smtplib.SMTP("127.0.0.1", 9, timeout=2)

    def with_resend():
        import resend
        resend.Emails.send({"from": "a", "to": ["b"], "subject": "c", "html": "d"})

    def with_aiohttp():
        import aiohttp

        async def go():
            async with aiohttp.ClientSession() as session:
                await session.post(NOWHERE, json={"to": "nobody"})
        asyncio.run(go())

    return {"httpx": with_httpx, "httpx (async)": with_async_httpx, "httpx2": with_httpx2,
            "httpx2 (async)": with_async_httpx2, "urllib3": with_urllib3,
            "http.client": with_urllib, "smtplib": with_smtp, "resend": with_resend, "aiohttp": with_aiohttp}


@pytest.mark.parametrize("path", sorted(_attempts()))
def test_an_outbound_call_is_refused_and_counted(path):
    with sends.nothing_leaves() as held:
        # Caught and named here rather than by pytest.raises: a way out the block misses fails with another error (a
        # closed local port refuses it, or another guard's refusal comes back wrapped by its library), which
        # pytest.raises would let through before this test's check.
        try:
            _attempts()[path]()
        except Exception as error:
            raised = error
        else:
            raised = None
    assert isinstance(raised, sends.SendRefused), f"{path} was not refused by the block: {raised!r}"
    assert held.attempts == [path]
    assert held.summary()["refused"] == [path]


def test_the_ways_out_are_put_back_when_the_block_ends():
    before = [(owner, name, getattr(owner, name)) for owner, name, _, _ in sends._outbound_paths()]
    with sends.nothing_leaves():
        assert all(getattr(owner, name) is not original for owner, name, original in before)
    assert all(getattr(owner, name) is original for owner, name, original in before)


def test_a_request_to_the_app_in_this_process_is_not_an_outbound_call(client):
    """The seed reaches the app's routes in-process. That is not a way out, and it must keep working."""
    with sends.nothing_leaves() as held:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert held.attempts == []


def test_the_database_is_still_reachable(mongo_db):
    with sends.nothing_leaves() as held:
        mongo_db.rows.insert_one({"id": "r"})
        assert mongo_db.rows.count_documents({}) == 1
    assert held.attempts == []


# ---- the app's mail function ------------------------------------------------------------------------------

def test_the_apps_mail_function_sends_nothing_and_logs_nothing(app, caplog, monkeypatch):
    """Routes hold the mail function under names, in closures and in tables of their own. What the function does
    is replaced for the length of the block, so every one of them reaches the stand-in: nothing is handed to a mail
    service, and no log line carries an address."""
    import mailer
    from core import lifespan

    real = mailer.send
    assert lifespan.send_email is real, "the app holds the mail function under a name of its own"
    in_a_table = {"send": mailer.send}                  # as the notice dispatcher is handed it
    in_a_closure = (lambda send: (lambda **kwargs: send(**kwargs)))(mailer.send)
    monkeypatch.setenv("RESEND_API_KEY", "re_not_a_real_key")      # with a key, the real function would call out
    address = "someone" + "@" + "example.invalid"

    with caplog.at_level(logging.DEBUG):
        with sends.nothing_leaves() as held:
            assert mailer.send is real and lifespan.send_email is real, "the same function, doing something else"
            answers = [
                asyncio.run(lifespan.send_email(to=address, subject="Welcome", template="welcome", variables={"a": 1})),
                asyncio.run(mailer.send(address, "An update", html="<p>hello</p>")),
                asyncio.run(in_a_table["send"](to=address, subject="Welcome", template="welcome")),
                asyncio.run(in_a_closure(to=address, subject="Invited", template="invite", variables={"link": "x"})),
            ]
            assert held.last_letter(address, "invite")["variables"] == {"link": "x"}
            assert held.last_letter(address)["template"] == "invite"
            assert held.last_letter("nobody" + "@" + "example.invalid") is None
    assert answers == [sends.NOT_SENT] * 4 and sends.NOT_SENT == {"status": "dev_logged", "dev": True}
    assert held.mail == {"welcome": 2, "untemplated": 1, "invite": 1}
    assert held.attempts == [], "the real function never reached the mail client"
    assert held.summary() == {"mail_not_sent": {"invite": 1, "untemplated": 1, "welcome": 2}, "refused": []}
    assert address not in caplog.text and "Welcome" not in caplog.text
    assert address not in str(held.summary())

    # Put back when the block ends: the real function runs again, and reaches for the mail client.
    assert mailer.send is real
    with sends.nothing_leaves() as second:
        pass
    assert second.letters == [] and second.mail == {}
    import resend
    reached = []
    monkeypatch.setattr(resend.Emails, "send", lambda params: reached.append(params["to"]) or {"id": "x"})
    assert asyncio.run(mailer.send(address, "After the block", html="<p>x</p>"))["status"] == "sent"
    assert reached == [[address]]


def test_the_guard_cannot_be_entered_twice():
    with sends.nothing_leaves():
        with pytest.raises(RuntimeError):
            with sends.nothing_leaves():
                pass


def test_the_stand_in_answers_what_the_app_answers_with_no_mail_service(monkeypatch, caplog):
    """The rows a route stores after "sending" are the rows an environment without a mail service stores."""
    import mailer

    monkeypatch.setenv("RESEND_API_KEY", "")
    with caplog.at_level(logging.CRITICAL):
        unconfigured = asyncio.run(mailer.send("nobody" + "@" + "example.invalid", "subject", html="<p>x</p>"))
    assert unconfigured == sends.NOT_SENT


# ---- notices the app queues for its dispatcher ---------------------------------------------------------------

def _queue(database, **more):
    row = {"id": "notice-" + more.pop("suffix", "1"), "barn_id": "barn-x", "event_type": "task.created",
           "category": "feed", "occurred_at": "2026-01-01T00:00:00+00:00", **more}
    sends.claim_new_notice(sends.NOTICE_COLLECTION, row)
    database[sends.NOTICE_COLLECTION].insert_one(dict(row))
    return row


def test_a_notice_stored_by_the_seed_is_out_of_the_dispatchers_reach(app_client, mongo_client, monkeypatch,
                                                                     isolated_app_database):
    """The app's own dispatcher, asked to take the notice, does not get it: it is already claimed."""
    import notifications

    async def no_pass(*args, **kwargs):                # the session app's own dispatcher stands still: the test
        return 0                                       # itself asks for the unclaimed notice below
    monkeypatch.setattr(notifications, "drain_once", no_pass)
    from core.db import db as app_db

    database = mongo_client[app_db.name]
    database[sends.NOTICE_COLLECTION].delete_many({"id": {"$in": ["notice-1", "notice-2"]}})
    try:
        claimed = _queue(database)
        assert claimed["dispatch_claim"]["token"] == sends.NOTICE_CLAIM_TOKEN
        unclaimed = {"id": "notice-2", "barn_id": "barn-x", "event_type": "task.created", "category": "feed",
                     "occurred_at": "2026-01-01T00:00:00+00:00"}
        database[sends.NOTICE_COLLECTION].insert_one(dict(unclaimed))

        async def take(event_id):
            return await notifications._claim(app_db, event_id)

        assert app_client.portal.call(take, "notice-1") is None
        taken = app_client.portal.call(take, "notice-2")       # the same notice without the claim is taken
        assert taken is not None and taken["id"] == "notice-2"
    finally:
        database[sends.NOTICE_COLLECTION].delete_many({"id": {"$in": ["notice-1", "notice-2"]}})


def test_the_claim_outlasts_a_run_and_ends(monkeypatch):
    import datetime as dt

    import notifications

    row = {"id": "n"}
    sends.claim_new_notice(sends.NOTICE_COLLECTION, row)
    until = dt.datetime.fromisoformat(row["dispatch_claim"]["until"])
    lease = until - notifications._now()
    assert dt.timedelta(hours=sends.NOTICE_LEASE_HOURS - 1) < lease <= dt.timedelta(hours=sends.NOTICE_LEASE_HOURS)


def test_only_a_queued_notice_is_claimed():
    other = {"id": "row"}
    sends.claim_new_notice("tasks", other)
    assert other == {"id": "row"}
    done = {"id": "n", "dispatched_at": "2026-01-01T00:00:00+00:00"}
    sends.claim_new_notice(sends.NOTICE_COLLECTION, done)
    assert "dispatch_claim" not in done


def test_a_notice_the_app_queues_with_an_upsert_is_stored_claimed(app_client, mongo_client, monkeypatch,
                                                                  isolated_app_database):
    """Some routes queue a notice with an upsert (insert it unless it is there). It is claimed like any other."""
    import notifications
    from core.db import db as app_db
    from scripts.sample_barn import tags

    async def no_pass(*args, **kwargs):                # the session app's own dispatcher stands still: the notice
        return 0                                       # that was already there is unclaimed, and it would take it
    monkeypatch.setattr(notifications, "drain_once", no_pass)

    database = mongo_client[app_db.name]
    events = database[sends.NOTICE_COLLECTION]
    events.delete_many({"id": {"$in": ["notice-upsert", "notice-there"]}})
    events.insert_one({"id": "notice-there", "barn_id": "barn-x", "event_type": "task.created"})
    event = {"id": "notice-upsert", "barn_id": "barn-x", "event_type": "task.created", "category": "feed",
             "occurred_at": "2026-01-01T00:00:00+00:00"}

    async def queue():
        await app_db[sends.NOTICE_COLLECTION].update_one({"id": event["id"]}, {"$setOnInsert": dict(event)}, upsert=True)
        await app_db[sends.NOTICE_COLLECTION].update_one(
            {"id": "notice-there"}, {"$setOnInsert": {"category": "feed"}}, upsert=True)
        return await notifications._claim(app_db, event["id"])

    try:
        with tags.tagging(database.name, on_insert=sends.claim_new_notice):
            taken = app_client.portal.call(queue)
        stored = events.find_one({"id": "notice-upsert"})
        assert stored["dispatch_claim"]["token"] == sends.NOTICE_CLAIM_TOKEN and tags.is_tagged(stored)
        assert taken is None, "the app's dispatcher does not get it"
        there = events.find_one({"id": "notice-there"})
        assert "dispatch_claim" not in there and not tags.is_tagged(there), "a notice that was already there is not claimed"
    finally:
        events.delete_many({"id": {"$in": ["notice-upsert", "notice-there"]}})


RELEASES = {
    "after an error, to try again": {"$set": {"dispatch_attempts": 1, "last_attempt_at": "2026-01-01T00:00:00+00:00"},
                                     "$unset": {"dispatch_claim": ""}},
    "held for quiet hours": {"$set": {"inbox_delivered_at": "2026-01-01T00:00:00+00:00", "hold_until": "2026-01-01T12:00:00+00:00"},
                             "$unset": {"dispatch_claim": ""}},
    "with nothing else": {"$unset": {"dispatch_claim": ""}},
}


@pytest.mark.parametrize("case", sorted(RELEASES))
def test_a_notice_the_dispatcher_puts_back_stays_claimed_by_the_seed(case):
    """The dispatcher lets go of a notice it has not finished (an error, a hold until morning). A server on the
    same database would then take it. Under the seed the notice is put back still claimed, with a new lease."""
    kept = sends.keep_notice_claim(sends.NOTICE_COLLECTION, RELEASES[case])
    assert kept["$set"]["dispatch_claim"]["token"] == sends.NOTICE_CLAIM_TOKEN
    assert "dispatch_claim" not in kept.get("$unset", {}) and kept.get("$unset", {"other": 1})
    assert {key: value for key, value in kept["$set"].items() if key != "dispatch_claim"} == RELEASES[case].get("$set", {})
    assert RELEASES[case]["$unset"] == {"dispatch_claim": ""}, "the app's own update is not changed in place"


def test_a_finished_notice_gives_up_its_claim_as_the_app_means_it_to():
    done = {"$set": {"dispatched_at": "2026-01-01T00:00:00+00:00", "dispatched_channels": ["inbox"]},
            "$unset": {"dispatch_claim": ""}}
    assert sends.keep_notice_claim(sends.NOTICE_COLLECTION, done) == done
    elsewhere = {"$unset": {"dispatch_claim": ""}}
    assert sends.keep_notice_claim("tasks", elsewhere) == elsewhere
    assert sends.keep_notice_claim(sends.NOTICE_COLLECTION, {"$set": {"dispatch_attempts": 2}}) == {"$set": {"dispatch_attempts": 2}}
    pipeline = [{"$set": {"dispatch_attempts": 2}}]
    assert sends.keep_notice_claim(sends.NOTICE_COLLECTION, pipeline) is pipeline


def test_a_notice_that_could_not_be_delivered_is_not_counted_and_stays_the_seeds(app_client, mongo_client, monkeypatch,
                                                                                 isolated_app_database):
    """The app's dispatcher fails once on a notice. It is not reported as delivered, it is still claimed by the
    seed (so no server takes it), and it is counted as waiting. The next pass delivers it."""
    import notifications
    from core.db import db as app_db
    from scripts.sample_barn import run as running
    from scripts.sample_barn import tags
    from scripts.sample_barn.driver import Driver

    database = mongo_client[app_db.name]
    events = database[sends.NOTICE_COLLECTION]
    ids = ["notice-fails", "notice-fine"]
    events.delete_many({"id": {"$in": ids}})
    real = notifications._dispatch_event
    failed = []

    async def fails_once(db, event, mailer=None):
        if event["id"] == "notice-fails" and not failed:
            failed.append(event["id"])
            raise RuntimeError("a moment's trouble")
        return await real(db, event, mailer)

    monkeypatch.setattr(notifications, "_dispatch_event", fails_once)

    async def take(event_id):
        return await notifications._claim(app_db, event_id)

    try:
        for suffix in ("fails", "fine"):
            row = {"id": f"notice-{suffix}", "barn_id": "barn-nobody", "event_type": "task.created", "category": "feed",
                   "occurred_at": "2026-01-01T00:00:00+00:00", **tags.tag_fields()}
            sends.claim_new_notice(sends.NOTICE_COLLECTION, row)
            events.insert_one(row)
        driver = Driver(app_client, ())
        with sends.nothing_leaves(), tags.tagging(database.name, on_insert=sends.claim_new_notice,
                                                  on_update=sends.keep_notice_claim):
            assert running.settle_notices(driver, database) == 1
            stuck = events.find_one({"id": "notice-fails"})
            assert "dispatched_at" not in stuck and stuck["dispatch_attempts"] == 1
            assert stuck["dispatch_claim"]["token"] == sends.NOTICE_CLAIM_TOKEN
            assert app_client.portal.call(take, "notice-fails") is None, "a server's dispatcher does not get it"
            assert running.notices_waiting(database) == 1
            assert running.settle_notices(driver, database) == 1
        done = events.find_one({"id": "notice-fails"})
        assert done.get("dispatched_at") and "dispatch_claim" not in done
        assert running.notices_waiting(database) == 0
    finally:
        events.delete_many({"id": {"$in": ids}})
        database.notifications.delete_many({"event_id": {"$in": ids}})


def test_a_message_does_not_wait_for_the_notice_the_seed_holds(app_client, mongo_client, monkeypatch,
                                                               isolated_app_database):
    """The app delivers a message's notice in the request that sends it, and waits for another pass that holds it.
    The seed holds each of its own and delivers it later, so the app asks for it once, leaves it, and the seed's
    own delivery still finds it."""
    import notifications
    from core.db import db as app_db
    from scripts.sample_barn import run as running
    from scripts.sample_barn import tags
    from scripts.sample_barn.driver import Driver

    database = mongo_client[app_db.name]
    event = {"id": "notice-told", "barn_id": "barn-nobody", "event_type": "task.created", "category": "feed",
             "occurred_at": "2026-01-01T00:00:00+00:00"}
    real, asked = notifications._claim, []

    async def counted(db, event_id):
        asked.append(event_id)
        return await real(db, event_id)

    async def send():                                  # as ``core/message_notices.emit`` does
        await app_db[sends.NOTICE_COLLECTION].update_one({"id": event["id"]}, {"$setOnInsert": dict(event)}, upsert=True)
        return await notifications.dispatch_now(app_db, event["id"])

    async def no_pass(*args, **kwargs):                # the session app's own dispatcher stands still: it would ask
        return 0                                       # for the notice too
    monkeypatch.setattr(notifications, "drain_once", no_pass)
    monkeypatch.setattr(notifications, "_claim", counted)
    wait = notifications.DISPATCH_WAIT_SECONDS
    assert wait > 0, "the app itself waits"
    with sends.nothing_leaves(), sends.own_claims_not_waited_for(), tags.tagging(
            database.name, on_insert=sends.claim_new_notice, on_update=sends.keep_notice_claim):
        assert app_client.portal.call(send) is False, "left to the pass that holds it, as when the wait runs out"
        assert asked.count(event["id"]) == 1, "asked once, not until the wait ran out"
        assert running.notices_waiting(database) == 1
        assert running.settle_notices(Driver(app_client, ()), database) == 1
    assert running.notices_waiting(database) == 0
    assert notifications.DISPATCH_WAIT_SECONDS == wait, "put back"


def test_a_notice_the_app_gave_up_on_is_not_counted_as_delivered(app_client, mongo_client, monkeypatch,
                                                                 isolated_app_database):
    """After its last try the app's dispatcher marks a notice done with an error in place of a channel: nobody was
    told. That is not a delivery. It is counted on its own line, and it is not waiting either."""
    import notifications
    from core.db import db as app_db
    from scripts.sample_barn import run as running
    from scripts.sample_barn import tags
    from scripts.sample_barn.driver import Driver

    database = mongo_client[app_db.name]
    events = database[sends.NOTICE_COLLECTION]

    async def always_fails(db, event, mailer=None):
        raise RuntimeError("trouble that does not pass")

    monkeypatch.setattr(notifications, "_dispatch_event", always_fails)
    row = {"id": "notice-given-up", "barn_id": "barn-nobody", "event_type": "task.created", "category": "feed",
           "occurred_at": "2026-01-01T00:00:00+00:00", **tags.tag_fields()}
    sends.claim_new_notice(sends.NOTICE_COLLECTION, row)
    events.insert_one(row)
    driver = Driver(app_client, ())
    with sends.nothing_leaves(), tags.tagging(database.name, on_insert=sends.claim_new_notice,
                                              on_update=sends.keep_notice_claim):
        counted = [running.settle_notices(driver, database) for _ in range(notifications.MAX_DISPATCH_ATTEMPTS + 1)]
    assert counted == [0] * (notifications.MAX_DISPATCH_ATTEMPTS + 1)
    stored = events.find_one({"id": "notice-given-up"})
    assert stored["dispatched_at"] and stored["dispatched_channels"] == [running.NOTICE_FAILED_CHANNEL]
    assert running.notices_waiting(database) == 0 and running.notices_failed(database) == 1
    report = running.Report(version="v", anchor="2026-01-01", notices_settled=sum(counted),
                            notices_failed=running.notices_failed(database))
    assert "Notices delivered inside the app only: 0." in report.lines()
    assert any(line.startswith("Notices the app could not deliver and gave up on: 1.") for line in report.lines())


def test_the_quiet_preferences_are_fields_the_apps_preference_route_takes():
    import notifications

    assert set(sends.QUIET_PREFERENCES) <= set(notifications.NotificationPrefsIn.model_fields)
    assert not any(value for value in sends.QUIET_PREFERENCES.values())
    assert not any(key.startswith("sms_") for key in sends.QUIET_PREFERENCES), "text messages are never opted in"
