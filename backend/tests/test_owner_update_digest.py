"""FF-29-R009 part (b), founder answer QR-029: "daily" (the default) reaches a
reader of a routine published care update through the owner daily digest's
"Owner updates" section. Each update lands in at most one email: never in
the digest when it was emailed one by one, never lost when the choice
changed between publishing and sending, and never replayed from a time the
reader had chosen "off". Titles only: the update's text is read in the app.

Real Mongo, private database, in process, behind
COMMS_FEATURES=owner_update_email with dispatch_ledger (part (a)'s harness).
"""
from datetime import datetime, timedelta, timezone

import notifications as N
import owner_digest as D
from core import owner_update_email as oue
from test_owner_update_email import ON, _choose, _publish, _scenario


async def _digest_ids(db, uid):
    payload = await D.build_digest_for_owner(db, uid)
    return [i["owner_update_id"] for i in (payload or {}).get("owner_updates") or []]


def test_daily_readers_get_the_update_in_their_digest_including_a_lessee_with_no_horse(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        update = await _publish(as_)
        await N.drain_once(db)
        assert sent == []                                   # everyone is on the default, daily
        assert await _digest_ids(db, "own1") == [update]
        lessee = await D.build_digest_for_owner(db, "lease1")
        assert lessee["sections"] == [] and lessee["horse_count"] == 0
        assert [i["owner_update_id"] for i in lessee["owner_updates"]] == [update]
        assert lessee["owner_updates"][0]["horse_name"] == "Halo"
        assert await _digest_ids(db, "own2") == []          # not a reader of Halo's update
    _scenario(check)


def test_an_update_emailed_one_by_one_is_not_repeated_in_the_digest(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        await N.drain_once(db)
        assert sent == [("own1", update)]
        event = await db.task_events.find_one({"id": oue.event_id(update)}, {"_id": 0})
        assert event[oue.EACH_EMAILED] == ["own1"]
        await _choose(as_, "own1", "daily")                 # even back on daily, it was already emailed
        assert await _digest_ids(db, "own1") == []
        assert await _digest_ids(db, "lease1") == [update]
    _scenario(check)


def test_published_while_daily_then_switched_to_each_still_lands_in_the_digest(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        update = await _publish(as_)
        await _choose(as_, "own1", "each")
        await N.drain_once(db)
        assert sent == []                                   # chosen after publishing: no individual email
        assert await _digest_ids(db, "own1") == [update]
    _scenario(check)


def test_published_while_each_then_switched_to_daily_before_dispatch_lands_in_the_digest(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        await _choose(as_, "own1", "daily")
        await N.drain_once(db)
        assert sent == []
        assert await _digest_ids(db, "own1") == [update]
    _scenario(check)


def test_off_at_digest_time_sends_nothing_and_nothing_published_while_off_is_replayed(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        update = await _publish(as_)
        await _choose(as_, "own1", "off")
        assert await _digest_ids(db, "own1") == []          # daily, then off before the digest: suppressed
        while_off = await _publish(as_)
        await _choose(as_, "own1", "daily")
        # Published while off: never sent. The earlier one was published under a
        # choice older than the last two kept (daily, off, daily): not sent either.
        assert await _digest_ids(db, "own1") == [] and while_off != update
    _scenario(check)


def test_a_choice_older_than_the_last_two_never_replays(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "off")
        update = await _publish(as_)
        await _choose(as_, "own1", "each")
        await _choose(as_, "own1", "daily")                 # off is no longer one of the last two choices
        assert await _digest_ids(db, "own1") == []
        assert update
    _scenario(check)


def test_an_update_archived_before_the_digest_reaches_no_one(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        update = await _publish(as_)
        await db.owner_updates.update_one({"id": update}, {"$set": {"archived_at": datetime.now(timezone.utc).isoformat()}})
        assert await _digest_ids(db, "own1") == [] and await D.build_digest_for_owner(db, "lease1") is None
    _scenario(check)


def test_the_digest_covers_updates_since_the_last_one_sent(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        first = await _publish(as_)
        mails = []

        async def send(**kw):
            mails.append(kw)
            return {"id": "m1"}
        result = await D.send_digest_to_owner(db, {"send": send}, "lease1")
        assert result["sent"] is True and mails[0]["subject"] == "EquineSync · New updates about your horses"
        assert await D.build_digest_for_owner(db, "lease1") is None     # already in the digest sent
        second = await _publish(as_)
        assert [i["owner_update_id"] for i in (await D.build_digest_for_owner(db, "lease1"))["owner_updates"]] == [second]
        assert first != second
    _scenario(check)


def test_the_email_names_the_horse_and_never_carries_the_updates_text(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _publish(as_)
        payload = await D.build_digest_for_owner(db, "lease1")
        html, text = D.render_digest_html(payload, "https://app.example"), D.render_digest_text(payload)
        assert "Owner updates" in html and "New update about Halo" in html and "https://app.example/my-horses" in html
        assert "OWNER UPDATES" in text and "New update about Halo" in text
        assert "good session" not in html and "good session" not in text
    _scenario(check)


def test_switched_off_the_digest_is_exactly_as_before(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")

    async def check(db, as_, sent):
        monkeypatch.setenv("COMMS_FEATURES", ON)
        await _publish(as_)
        monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")
        assert await D.build_digest_for_owner(db, "lease1") is None
        assert await D.build_digest_for_owner(db, "own1") is None    # no care events: no digest, as before
    _scenario(check)


def test_a_change_of_choice_keeps_the_one_before_it(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        each = await _choose(as_, "own1", "each")
        prefs = await db.notification_preferences.find_one({"user_id": "own1"}, {"_id": 0})
        assert prefs["owner_update_email_previous"] == "daily" and prefs["owner_update_email_previous_since"] is None
        await _choose(as_, "own1", "off")
        prefs = await db.notification_preferences.find_one({"user_id": "own1"}, {"_id": 0})
        assert prefs["owner_update_email_previous"] == "each"
        assert prefs["owner_update_email_previous_since"] == each["changed_at"]
    _scenario(check)


def test_the_cadence_in_force_at_a_moment():
    t = lambda h: (datetime(2026, 10, 31, tzinfo=timezone.utc) + timedelta(hours=h)).isoformat()
    assert oue.cadence_at({}, t(1)) == "daily"
    prefs = {"owner_update_email": "each", "owner_update_email_changed_at": t(5)}
    assert oue.cadence_at(prefs, t(6)) == "each" and oue.cadence_at(prefs, t(4)) == "daily"
    prefs.update({"owner_update_email_previous": "off", "owner_update_email_previous_since": t(2)})
    assert oue.cadence_at(prefs, t(3)) == "off" and oue.cadence_at(prefs, t(1)) is None
    assert oue.cadence_at(prefs, "not a time") is None
