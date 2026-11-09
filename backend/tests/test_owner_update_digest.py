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
        # The choice at sending decides among updates published under a choice that sends.
        assert await _digest_ids(db, "own1") == [update] and while_off != update
    _scenario(check)


def test_published_while_off_is_never_sent_whatever_came_after(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "off")
        update = await _publish(as_)
        await _choose(as_, "own1", "each")
        await _choose(as_, "own1", "daily")
        assert await _digest_ids(db, "own1") == [] and update
    _scenario(check)


def test_daily_each_daily_before_the_digest_keeps_a_pending_update(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        update = await _publish(as_)
        await _choose(as_, "own1", "each")
        await _choose(as_, "own1", "daily")
        await N.drain_once(db)
        assert sent == [] and await _digest_ids(db, "own1") == [update]
    _scenario(check)


def test_the_weekly_recap_does_not_move_the_daily_window(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        update = await _publish(as_)
        later = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        await db.notification_digest_log.insert_one({"id": "w1", "owner_user_id": "lease1", "sent_at": later,
                                                     "for_week": "2026-W44", "kind": "weekly"})
        payload = await D.build_digest_for_owner(db, "lease1", now=datetime.now(timezone.utc) + timedelta(minutes=10))
        assert [i["owner_update_id"] for i in payload["owner_updates"]] == [update]
    _scenario(check)


def test_an_update_published_while_the_last_digest_was_sending_comes_next_time(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        window_end = datetime.now(timezone.utc).isoformat()
        update = await _publish(as_)                         # after the window closed, before the row was written
        logged = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
        await db.notification_digest_log.insert_one({"id": "d1", "owner_user_id": "lease1", "sent_at": logged,
                                                     "for_date": "2026-10-31", "window_until": window_end})
        payload = await D.build_digest_for_owner(db, "lease1", now=datetime.now(timezone.utc) + timedelta(minutes=1))
        assert [i["owner_update_id"] for i in payload["owner_updates"]] == [update]
    _scenario(check)


def test_held_for_quiet_hours_then_switched_to_daily_lands_in_the_digest(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)

        async def hold(_db, _event):
            return (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()
        monkeypatch.setattr(N, "_quiet_hold", hold)
        await N.drain_once(db)
        event = await db.task_events.find_one({"id": oue.event_id(update)}, {"_id": 0})
        assert sent == [] and event[oue.EACH_EMAILED] == ["own1"] and event.get("hold_until")
        await _choose(as_, "own1", "daily")                 # before the hold ends

        async def no_hold(_db, _event):
            return None
        monkeypatch.setattr(N, "_quiet_hold", no_hold)
        await db.task_events.update_one({"id": event["id"]}, {"$set": {"hold_until": datetime.now(timezone.utc).isoformat()}})
        await N.drain_once(db)
        event = await db.task_events.find_one({"id": event["id"]}, {"_id": 0})
        assert sent == [] and event.get(oue.EACH_EMAILED) == []
        assert await _digest_ids(db, "own1") == [update]
    _scenario(check)


def test_a_digest_sent_during_the_hold_takes_the_update_over_and_the_release_sends_nothing(monkeypatch):
    """The default digest hour (07:00 UTC) falls inside the default quiet hours in US time zones."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)

        async def hold(_db, _event):
            return (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()
        monkeypatch.setattr(N, "_quiet_hold", hold)
        await N.drain_once(db)
        await _choose(as_, "own1", "daily")
        mails = []

        async def send(**kw):
            mails.append(kw)
            return {"id": "m"}
        result = await D.send_digest_to_owner(db, {"send": send}, "own1")
        assert result["sent"] is True and "New update about Halo" in mails[0]["text"]
        event = await db.task_events.find_one({"id": oue.event_id(update)}, {"_id": 0})
        assert event.get(oue.EACH_EMAILED) == [] and event[oue.DIGEST_CLAIMED] == ["own1"]
        await _choose(as_, "own1", "each")                  # even back on "each" before the release

        async def no_hold(_db, _event):
            return None
        monkeypatch.setattr(N, "_quiet_hold", no_hold)
        await db.task_events.update_one({"id": event["id"]}, {"$set": {"hold_until": datetime.now(timezone.utc).isoformat()}})
        await N.drain_once(db)
        assert sent == []
    _scenario(check)


def test_an_email_taken_in_the_ledger_is_never_taken_over_or_taken_back(monkeypatch):
    """A pass that sent and then stopped before recording the dispatch."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        eid = oue.event_id(update)
        await db.task_events.update_one({"id": eid}, {"$set": {oue.EACH_EMAILED: ["own1"]}})
        await db[oue.DELIVERY_LEDGER].insert_one({"_id": "k1", "event_id": eid, "user_id": "own1", "channel": "email",
                                                  "state": "accepted"})
        await _choose(as_, "own1", "daily")
        assert await _digest_ids(db, "own1") == []
        event = await db.task_events.find_one({"id": eid}, {"_id": 0})
        await N._dispatch_event(db, event, None)
        event = await db.task_events.find_one({"id": eid}, {"_id": 0})
        assert event[oue.EACH_EMAILED] == ["own1"] and await _digest_ids(db, "own1") == []
    _scenario(check)


def test_a_claimed_reader_is_not_emailed_even_if_the_cadence_check_would_allow_it(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        await db.task_events.update_one({"id": oue.event_id(update)}, {"$set": {oue.DIGEST_CLAIMED: ["own1"]}})
        monkeypatch.setattr(oue, "wants_each_email", lambda prefs, event: True)
        await N.drain_once(db)
        event = await db.task_events.find_one({"id": oue.event_id(update)}, {"_id": 0})
        # The forced check emails the unclaimed reader (lease1); never the claimed one.
        assert sent == [("lease1", update)] and "own1" not in (event.get(oue.EACH_EMAILED) or [])
    _scenario(check)


def test_a_minors_guardian_copy_counts_as_the_minors_email(monkeypatch):
    """The minor's own row is held; a guardian's row is keyed by the guardian."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        eid = oue.event_id(update)
        await db.task_events.update_one({"id": eid}, {"$set": {oue.EACH_EMAILED: ["own1"]}})
        from core import minor_communication as mc

        async def guardians_of(_db, *, barn_id, user_ids):
            return [{"user_id": u, "guardian_user_ids": ["guardian-1"]} for u in user_ids if u == "own1"]
        monkeypatch.setattr(mc, "resolve_minor_recipients", guardians_of)
        await db[oue.DELIVERY_LEDGER].insert_many([
            {"_id": "own", "event_id": eid, "user_id": "own1", "channel": "email", "state": "held"},
            {"_id": "l1", "event_id": eid, "user_id": "lease1", "channel": "email", "state": "accepted"},
            {"_id": "g1", "event_id": eid, "user_id": "guardian-1", "channel": "email", "state": "deferred"}])
        # Another reader's email does not count; the guardian's is only deferred.
        assert await oue.each_email_taken(db, eid, "own1", "barn-a") is False
        await db[oue.DELIVERY_LEDGER].update_one({"_id": "g1"}, {"$set": {"state": "accepted"}})
        assert await oue.each_email_taken(db, eid, "own1", "barn-a") is True
        await _choose(as_, "own1", "daily")
        assert await _digest_ids(db, "own1") == []
    _scenario(check)


def test_a_held_minor_whose_guardian_has_not_had_it_is_taken_over_by_the_digest(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        eid = oue.event_id(update)
        from core import minor_communication as mc

        async def guardians_of(_db, *, barn_id, user_ids):
            return [{"user_id": u, "guardian_user_ids": ["guardian-1"]} for u in user_ids if u == "own1"]
        monkeypatch.setattr(mc, "resolve_minor_recipients", guardians_of)
        await db.task_events.update_one({"id": eid}, {"$set": {oue.EACH_EMAILED: ["own1"]}})
        await db[oue.DELIVERY_LEDGER].insert_many([
            {"_id": "own", "event_id": eid, "user_id": "own1", "channel": "email", "state": "held"},
            {"_id": "l1", "event_id": eid, "user_id": "lease1", "channel": "email", "state": "accepted"},
            {"_id": "g1", "event_id": eid, "user_id": "guardian-1", "channel": "email", "state": "deferred"}])
        await _choose(as_, "own1", "daily")
        assert await _digest_ids(db, "own1") == [update]
        event = await db.task_events.find_one({"id": eid}, {"_id": 0})
        assert event[oue.DIGEST_CLAIMED] == ["own1"]
    _scenario(check)


def test_a_note_is_never_taken_back_once_the_update_was_emailed(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        await N.drain_once(db)
        assert sent == [("own1", update)]
        await _choose(as_, "own1", "daily")
        event = await db.task_events.find_one({"id": oue.event_id(update)}, {"_id": 0})
        await N._dispatch_event(db, event, None)             # a later pass over the same event
        event = await db.task_events.find_one({"id": event["id"]}, {"_id": 0})
        assert event[oue.EACH_EMAILED] == ["own1"] and await _digest_ids(db, "own1") == []
    _scenario(check)


def test_an_owner_by_barn_membership_gets_the_owner_updates_only(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await db.users.insert_one({"id": "multi1", "barn_id": "barn-b", "email": "multi1@example.com",
                                   "full_name": "Multi", "role": "trainer"})
        await db.account_memberships.insert_one({"user_id": "multi1", "barn_id": "barn-a", "account_type": "facility",
                                                 "role": "horse_owner", "membership_status": "active", "source": "invite"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["multi1"]}})
        await db.horses.insert_one({"id": "h9", "barn_id": "barn-b", "name": "Own Horse", "owner_id": "multi1"})
        update = await _publish(as_)
        mails = []

        async def send(**kw):
            mails.append(kw)
            return {"id": "m"}
        await D.run_daily_digest_pass(db, {"send": send})
        mine = [m for m in mails if m["to"] == "multi1@example.com"]
        assert len(mine) == 1 and mine[0]["subject"] == "EquineSync · New updates about your horses"
        assert "New update about Halo" in mine[0]["text"] and "OWN HORSE" not in mine[0]["text"]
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
        assert "Owner updates" in html and "New update about Halo" in html and "https://app.example/dashboard" in html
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


def test_a_change_of_choice_keeps_the_earlier_ones(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        stamped = await _choose(as_, "own1", "daily")       # saving the default only stamps the moment
        each = await _choose(as_, "own1", "each")
        await _choose(as_, "own1", "off")
        prefs = await db.notification_preferences.find_one({"user_id": "own1"}, {"_id": 0})
        assert prefs[oue.HISTORY] == [{"cadence": "daily", "since": None}, {"cadence": "daily", "since": stamped["changed_at"]},
                                      {"cadence": "each", "since": each["changed_at"]}]
    _scenario(check)


def test_the_cadence_in_force_at_a_moment():
    t = lambda h: (datetime(2026, 10, 31, tzinfo=timezone.utc) + timedelta(hours=h)).isoformat()
    assert oue.cadence_at({}, t(1)) == "daily"
    prefs = {"owner_update_email": "each", "owner_update_email_changed_at": t(5)}
    assert oue.cadence_at(prefs, t(6)) == "each" and oue.cadence_at(prefs, t(4)) == "daily"   # only stamped before
    prefs[oue.HISTORY] = [{"cadence": "daily", "since": None}, {"cadence": "off", "since": t(2)}]
    assert oue.cadence_at(prefs, t(3)) == "off" and oue.cadence_at(prefs, t(1)) == "daily"
    prefs[oue.HISTORY] = [{"cadence": "off", "since": t(2)}]                                   # history trimmed
    assert oue.cadence_at(prefs, t(1)) is None
    assert oue.cadence_at(prefs, "not a time") is None
