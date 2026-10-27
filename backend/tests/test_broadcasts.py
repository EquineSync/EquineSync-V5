"""FF-28-R004 to R007: broadcasts are sent in-app to a freshly reviewed audience,
replies are private to one client and the current handlers, and handler
changes are explicit, audited and end access without erasing what was written.

Real MongoDB, behind COMMS_FEATURES=broadcasts (founder row B37: in-app now,
email and SMS held until each channel's proof).
"""
import pytest

from test_broadcast_audiences import BARN, ids, membership, on_mongo, review, user  # noqa: F401


async def expire_lease(db):
    """What an interrupted delivery looks like once its lease has run out."""
    await db.broadcasts.update_many({}, {"$set": {"delivery_lease_until": "2000-01-01T00:00:00+00:00"}})


async def send(api, criteria, token, request_id="req-000001", subject="Arena closed Saturday", body="Footing work."):
    return await api.post("/api/broadcasts", json={"subject": subject, "body": body, "criteria": criteria,
                                                   "review_token": token, "request_id": request_id})


async def sent_everyone(as_):
    api = as_("mgr")
    first = (await review(api, {"kind": "facility_clients"})).json()
    r = await send(api, first["criteria"], first["review_token"])
    assert r.status_code == 200, r.text
    return r.json()


def test_a_send_delivers_in_app_to_the_reviewed_audience_and_holds_email_and_sms(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        assert sent["recipient_count"] == 5
        assert sent["channels"] == {"in_app": "delivered", "email": "held_pending_proof", "sms": "held_pending_proof"}
        assert sent["handler_user_ids"] == ["mgr"] and "recipients" not in sent
        receipts = await db.broadcast_receipts.find({"broadcast_id": sent["id"]}).to_list(10)
        assert sorted(r["user_id"] for r in receipts) == ["aunt-1", "mom-1", "owner-1", "owner-2", "teen-1"]
        notes = await db.notifications.find({"event_type": "broadcast.received"}).to_list(10)
        assert len(notes) == 5 and all(n["link"] == f"/broadcasts/received/{sent['id']}" for n in notes)
    on_mongo(scenario)


def test_a_repeated_request_returns_the_same_broadcast_and_a_reused_id_is_refused(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        api = as_("mgr")
        again = await send(api, {"kind": "facility_clients"}, "0" * 64)
        assert again.status_code == 200 and again.json()["id"] == sent["id"]
        assert await db.broadcast_receipts.count_documents({}) == 5
        other = await send(api, {"kind": "facility_clients"}, "0" * 64, body="Something else")
        assert other.status_code == 409
    on_mongo(scenario)


def test_a_send_on_a_stale_review_is_refused_with_the_new_review(on_mongo):
    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        await db.users.insert_one(user("owner-4", "horse_owner"))
        await db.account_memberships.insert_one(membership("owner-4", "horse_owner"))
        r = await send(api, first["criteria"], first["review_token"])
        assert r.status_code == 409 and r.json()["detail"]["code"] == "audience_changed"
        assert "owner-4" in ids(r.json()["detail"]["review"])
        assert await db.broadcasts.count_documents({}) == 0 and await db.broadcast_receipts.count_documents({}) == 0
    on_mongo(scenario)


def test_a_recipient_reads_their_copy_without_seeing_who_else_received_it(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        mine = (await as_("owner-1").get("/api/broadcasts/received")).json()["broadcasts"]
        assert [b["id"] for b in mine] == [sent["id"]] and mine[0]["read_at"] is None
        assert set(mine[0]) == {"id", "subject", "body", "sender_name", "barn_id", "sent_at", "read_at"}
        one = (await as_("owner-1").get(f"/api/broadcasts/received/{sent['id']}")).json()
        assert one["read_at"]
        assert (await as_("far-owner").get(f"/api/broadcasts/received/{sent['id']}")).status_code == 404
        assert (await as_("trainer-1").get(f"/api/broadcasts/received/{sent['id']}")).status_code == 404
    on_mongo(scenario)


async def reply(api, bid, body="Is the round pen open?", request_id="rep-000001"):
    return await api.post(f"/api/broadcasts/received/{bid}/replies", json={"body": body, "request_id": request_id})


def test_a_reply_is_private_to_that_client_and_the_current_handlers(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        r = await reply(as_("owner-1"), sent["id"])
        assert r.status_code == 200, r.text
        thread = r.json()
        assert thread["client_user_id"] == "owner-1" and [m["body"] for m in thread["messages"]] == ["Is the round pen open?"]
        assert (await as_("mgr").get(f"/api/broadcast-threads/{thread['id']}")).status_code == 200
        for outsider in ("trainer-1", "owner-2", "groom-1"):
            assert (await as_(outsider).get(f"/api/broadcast-threads/{thread['id']}")).status_code == 404, outsider
        assert await db.notifications.count_documents({"event_type": "broadcast.reply", "user_id": "mgr"}) == 1
        # The same reply retried is one message; the manager answers in the thread.
        await reply(as_("owner-1"), sent["id"])
        answer = await as_("mgr").post(f"/api/broadcast-threads/{thread['id']}/messages",
                                       json={"body": "Yes, until noon.", "request_id": "ans-000001"})
        assert [m["body"] for m in answer.json()["messages"]] == ["Is the round pen open?", "Yes, until noon."]
        assert [t["id"] for t in (await as_("owner-2").get("/api/broadcast-threads")).json()["threads"]] == []
    on_mongo(scenario)


def test_a_teens_reply_includes_their_guardian_only_while_they_are_still_the_guardian(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        thread = (await reply(as_("teen-1"), sent["id"])).json()
        assert (await as_("aunt-1").get(f"/api/broadcast-threads/{thread['id']}")).status_code == 200
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "revoked"}})
        assert (await as_("aunt-1").get(f"/api/broadcast-threads/{thread['id']}")).status_code == 404
    on_mongo(scenario)


def test_handlers_change_explicitly_with_a_reason_and_removal_ends_access_but_keeps_what_was_written(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        thread = (await reply(as_("owner-1"), sent["id"])).json()
        mgr = as_("mgr")
        path = f"/api/broadcasts/{sent['id']}/handlers"
        assert (await mgr.post(path, json={"user_id": "owner-2", "action": "add", "reason": "x"})).status_code == 422
        added = await mgr.post(path, json={"user_id": "trainer-1", "action": "add", "reason": "Covering lessons"})
        assert added.status_code == 200 and added.json()["handler_user_ids"] == ["mgr", "trainer-1"]
        trainer = as_("trainer-1")
        assert (await trainer.post(path, json={"user_id": "mgr", "action": "remove", "reason": "x"})).status_code == 403
        await trainer.post(f"/api/broadcast-threads/{thread['id']}/messages",
                           json={"body": "I can help.", "request_id": "tr-0000001"})
        mgr = as_("mgr")
        removed = await mgr.post(path, json={"user_id": "trainer-1", "action": "remove", "reason": "Back from leave"})
        assert removed.json()["handler_user_ids"] == ["mgr"]
        assert [h["action"] for h in removed.json()["handler_history"]] == ["add", "add", "remove"]
        assert (await as_("trainer-1").get(f"/api/broadcast-threads/{thread['id']}")).status_code == 404
        kept = (await as_("mgr").get(f"/api/broadcast-threads/{thread['id']}")).json()
        assert "I can help." in [m["body"] for m in kept["messages"]]
        last = await as_("mgr").post(path, json={"user_id": "mgr", "action": "remove", "reason": "x"})
        assert last.status_code == 422
    on_mongo(scenario)


def test_a_handler_named_in_a_stop_contact_request_cannot_write_to_that_minor(on_mongo):
    restriction = {"id": "rx-1", "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1", "scope": "adult",
                   "adult_user_id": "trainer-1", "barn_id": BARN, "status": "active"}

    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        thread = (await reply(as_("teen-1"), sent["id"])).json()
        await as_("mgr").post(f"/api/broadcasts/{sent['id']}/handlers",
                              json={"user_id": "trainer-1", "action": "add", "reason": "Lessons"})
        r = await as_("trainer-1").post(f"/api/broadcast-threads/{thread['id']}/messages",
                                        json={"body": "Hi", "request_id": "tr-0000002"})
        assert r.status_code == 403
    on_mongo(scenario, extra={"minor_contact_restrictions": [restriction]})


def test_a_client_whose_place_in_the_barn_ended_cannot_reply(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        await db.account_memberships.update_one({"user_id": "owner-1"}, {"$set": {"membership_status": "ended"}})
        assert (await reply(as_("owner-1"), sent["id"])).status_code == 403
    on_mongo(scenario)


def test_the_switch_off_hides_every_broadcast_route(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")

    async def scenario(db, as_):
        api = as_("owner-1")
        for path in ("/api/broadcasts/received", "/api/broadcast-threads", "/api/broadcasts/sent"):
            assert (await api.get(path)).status_code == 404, path
    on_mongo(scenario)


def test_a_retried_reply_is_one_message_and_one_notice(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        await reply(as_("owner-1"), sent["id"])
        await reply(as_("owner-1"), sent["id"])
        assert await db.broadcast_thread_messages.count_documents({}) == 1
        assert await db.notifications.count_documents({"event_type": "broadcast.reply", "user_id": "mgr"}) == 1
    on_mongo(scenario)


def test_a_former_guardian_neither_lists_the_thread_nor_is_notified(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        thread = (await reply(as_("teen-1"), sent["id"])).json()
        assert [t["id"] for t in (await as_("aunt-1").get("/api/broadcast-threads")).json()["threads"]] == [thread["id"]]
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "revoked"}})
        assert (await as_("aunt-1").get("/api/broadcast-threads")).json()["threads"] == []
        before = await db.notifications.count_documents({"user_id": "aunt-1", "event_type": "broadcast.reply"})
        # With no current guardian the handler may not write to the teen at all.
        r = await as_("mgr").post(f"/api/broadcast-threads/{thread['id']}/messages",
                                  json={"body": "Noted.", "request_id": "ans-000002"})
        assert r.status_code == 403
        assert await db.notifications.count_documents({"user_id": "aunt-1", "event_type": "broadcast.reply"}) == before
    on_mongo(scenario)


def test_an_unrestricted_handler_writes_to_a_teen_with_a_current_guardian_who_is_notified(on_mongo):
    async def scenario(db, as_):
        sent = await sent_everyone(as_)
        thread = (await reply(as_("teen-1"), sent["id"])).json()
        before = await db.notifications.count_documents({"user_id": "aunt-1", "event_type": "broadcast.reply"})
        assert before == 1  # the teen's own reply
        r = await as_("mgr").post(f"/api/broadcast-threads/{thread['id']}/messages",
                                  json={"body": "See you Saturday.", "request_id": "ans-000003"})
        assert r.status_code == 200
        assert await db.notifications.count_documents({"user_id": "aunt-1", "event_type": "broadcast.reply"}) == 2
    on_mongo(scenario)


def test_an_interrupted_send_is_finished_by_its_retry(on_mongo, monkeypatch):
    from core import broadcasts as core

    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        real = core._notify
        calls = {"n": 0}

        async def flaky(db_, uid, **kw):
            calls["n"] += 1
            if calls["n"] == 3:
                raise RuntimeError("connection reset mid-send")
            return await real(db_, uid, **kw)
        monkeypatch.setattr(core, "_notify", flaky)
        with pytest.raises(RuntimeError):
            await send(api, first["criteria"], first["review_token"])
        assert (await db.broadcasts.find_one({}))["delivery_state"] == "delivering"
        monkeypatch.setattr(core, "_notify", real)
        await expire_lease(db)
        again = await send(api, first["criteria"], first["review_token"])
        assert again.status_code == 200
        assert await db.broadcast_receipts.count_documents({}) == 5
        assert await db.notifications.count_documents({"event_type": "broadcast.received"}) == 5
        assert (await db.broadcasts.find_one({}))["delivery_state"] == "delivered"
    on_mongo(scenario)


def test_a_guardian_copy_recipient_replies_only_while_their_student_is_a_client_here(on_mongo):
    async def scenario(db, as_):
        # aunt-1 is a guardian of teen-1 but not a member of the barn herself.
        await db.account_memberships.delete_one({"user_id": "aunt-1"})
        sent = await sent_everyone(as_)
        assert (await reply(as_("aunt-1"), sent["id"])).status_code == 200
        await db.account_memberships.update_one({"user_id": "teen-1"}, {"$set": {"membership_status": "ended"}})
        assert (await reply(as_("aunt-1"), sent["id"], request_id="rep-000002")).status_code == 403
    on_mongo(scenario)


def test_other_handlers_see_a_named_audience_only_as_a_count(on_mongo):
    async def scenario(db, as_):
        api = as_("mgr")
        named = (await review(api, {"kind": "named", "user_ids": ["owner-1", "owner-2"]})).json()
        sent = (await send(api, named["criteria"], named["review_token"])).json()
        await api.post(f"/api/broadcasts/{sent['id']}/handlers",
                       json={"user_id": "trainer-1", "action": "add", "reason": "Helping"})
        mine = (await as_("mgr").get("/api/broadcasts/sent")).json()["broadcasts"][0]
        theirs = (await as_("trainer-1").get("/api/broadcasts/sent")).json()["broadcasts"][0]
        assert mine["criteria"]["user_ids"] == ["owner-1", "owner-2"]
        assert theirs["criteria"]["user_ids"] is None and theirs["criteria"]["named_count"] == 2
    on_mongo(scenario)


def test_finishing_an_interrupted_send_skips_anyone_who_left_meanwhile_and_records_the_audit(on_mongo, monkeypatch):
    from core import broadcasts as core

    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        real = core._notify
        audits = []

        async def record(**kwargs):
            audits.append(kwargs.get("action"))
        monkeypatch.setattr("core.audit.record", record)

        async def dying(db_, uid, **kw):
            raise RuntimeError("process died after the broadcast row was written")
        monkeypatch.setattr(core, "_notify", dying)
        with pytest.raises(RuntimeError):
            await send(api, first["criteria"], first["review_token"])
        monkeypatch.setattr(core, "_notify", real)
        await expire_lease(db)
        await db.account_memberships.update_one({"user_id": "owner-2"}, {"$set": {"membership_status": "ended"}})
        assert (await send(api, first["criteria"], first["review_token"])).status_code == 200
        notified = {n["user_id"] for n in await db.notifications.find({"event_type": "broadcast.received"}).to_list(10)}
        assert "owner-2" not in notified and "owner-1" in notified
        assert audits.count("broadcast.sent") == 1
        row = await db.broadcasts.find_one({})
        assert row["delivered_count"] == 4 and row["dropped_count"] == 1
    on_mongo(scenario)


def _dying_send(core, monkeypatch):
    async def dying(db_, uid, **kw):
        raise RuntimeError("process died after the broadcast row was written")
    monkeypatch.setattr(core, "_notify", dying)


def test_a_duplicate_request_while_delivery_is_still_running_does_not_deliver_or_audit_again(on_mongo, monkeypatch):
    from core import broadcasts as core

    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        real = core._notify
        _dying_send(core, monkeypatch)
        with pytest.raises(RuntimeError):
            await send(api, first["criteria"], first["review_token"])
        monkeypatch.setattr(core, "_notify", real)
        again = (await send(api, first["criteria"], first["review_token"])).json()
        assert again["delivery_state"] == "delivering"  # too recent to be called interrupted
        assert await db.notifications.count_documents({"event_type": "broadcast.received"}) == 0
    on_mongo(scenario)


def test_a_recovery_whose_audience_can_no_longer_be_computed_is_abandoned_on_the_record(on_mongo, monkeypatch):
    from core import broadcasts as core

    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        real = core._notify
        audits = []

        async def record(**kwargs):
            audits.append(kwargs)
        monkeypatch.setattr("core.audit.record", record)
        _dying_send(core, monkeypatch)
        with pytest.raises(RuntimeError):
            await send(api, first["criteria"], first["review_token"])
        monkeypatch.setattr(core, "_notify", real)
        await expire_lease(db)
        # The audience can no longer be computed for this sender (here: it grew past its bound;
        # a role change raises the same way).
        from core import broadcast_audiences
        monkeypatch.setattr(broadcast_audiences, "MAX_CANDIDATES", 1)
        r = await send(as_("mgr"), first["criteria"], first["review_token"])
        assert r.status_code == 200 and r.json()["delivery_state"] == "abandoned"
        assert r.json()["dropped_count"] == 5 - r.json()["delivered_count"]
        assert [a["action"] for a in audits] == ["broadcast.delivery_abandoned"]
        assert await db.notifications.count_documents({"event_type": "broadcast.received"}) == 0
    on_mongo(scenario)


def test_a_recovery_that_itself_died_is_taken_over_once_its_lease_runs_out(on_mongo, monkeypatch):
    from core import broadcasts as core

    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        real = core._notify
        _dying_send(core, monkeypatch)
        with pytest.raises(RuntimeError):
            await send(api, first["criteria"], first["review_token"])
        await expire_lease(db)
        with pytest.raises(RuntimeError):  # the recovering request dies too
            await send(api, first["criteria"], first["review_token"])
        assert (await db.broadcasts.find_one({}))["delivery_state"] == "recovering"
        monkeypatch.setattr(core, "_notify", real)
        assert (await send(api, first["criteria"], first["review_token"])).json()["delivery_state"] == "recovering"
        await expire_lease(db)
        done = (await send(api, first["criteria"], first["review_token"])).json()
        assert done["delivery_state"] == "delivered" and done["delivered_count"] == 5
    on_mongo(scenario)


def test_a_slow_original_that_lost_its_lease_neither_finishes_nor_audits_over_the_recovery(on_mongo, monkeypatch):
    from core import broadcasts as core

    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        audits = []

        async def record(**kwargs):
            audits.append(kwargs.get("action"))
        monkeypatch.setattr("core.audit.record", record)
        real_finish = core._finish

        async def taken_over(db_, row, token, state):
            # Before the original finishes, a retry took the delivery over.
            await db_.broadcasts.update_one({"_id": row["id"]}, {"$set": {"delivery_token": "someone-else"}})
            return await real_finish(db_, row, token, state)
        monkeypatch.setattr(core, "_finish", taken_over)
        r = await send(api, first["criteria"], first["review_token"])
        assert r.status_code == 200 and r.json()["delivery_state"] == "delivering"
        assert audits.count("broadcast.sent") == 0
    on_mongo(scenario)


def test_a_stalled_original_stops_delivering_the_moment_its_delivery_is_taken_over(on_mongo, monkeypatch):
    from core import broadcasts as core

    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        real = core._notify
        calls = {"n": 0}

        async def stalled(db_, uid, **kw):
            calls["n"] += 1
            await real(db_, uid, **kw)
            if calls["n"] == 2:
                # The original stalls here; a retry takes the delivery over.
                await db_.broadcasts.update_one({}, {"$set": {"delivery_token": "the-recovery"}})
        monkeypatch.setattr(core, "_notify", stalled)
        r = await send(api, first["criteria"], first["review_token"])
        assert r.status_code == 200 and r.json()["delivery_state"] == "delivering"
        assert await db.notifications.count_documents({"event_type": "broadcast.received"}) == 2
    on_mongo(scenario)
