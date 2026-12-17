"""A task's own title is free text ("Bute for Comet and Willow") and its events reach the owners of every horse on it,
so only a reader who may read every horse on the task reads it; anyone else gets the category's words and only their
own horses (lead, 15 Nov 2026; core/task_event_scope.py). The rule is the care records' (horse_scope.care_read_filter):
barn staff the barn's horses less the FD-27 fence, anyone else their own horses, in the event's barn. Real MongoDB."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

from motor.motor_asyncio import AsyncIOMotorClient

import notifications
from core import task_event_scope as scope

BARN = "barn_tts"
NOW = datetime.now(timezone.utc)


def _iso(**ago) -> str:
    return (NOW - timedelta(**ago)).isoformat()


def _world(check):
    """A fresh database: Comet (Olive's) and Willow (Wren's) in one barn, a manager, a co-owner of both, and a person
    from another barn."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = mongo[f"{os.environ.get('DB_NAME', 'equinesync_test')}_tts_{uuid.uuid4().hex[:8]}"]
        try:
            await db.barns.insert_one({"id": BARN, "name": "Title Barn", "status": "active"})
            for uid, role, barn in (("olive", "horse_owner", BARN), ("wren", "horse_owner", BARN),
                                    ("cora", "horse_owner", BARN), ("mia", "barn_manager", BARN),
                                    ("fenced", "barn_manager", BARN), ("away", "barn_manager", "barn_far"),
                                    ("vet", "veterinarian", BARN)):
                await db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(),
                                           "role": role, "barn_id": barn, "account_status": "active",
                                           "role_status": "active", "created_at": _iso(days=30)})
            await db.horses.insert_many([
                {"id": "comet", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "olive",
                 "owner_user_id": "olive", "secondary_owner_ids": ["cora"]},
                {"id": "willow", "barn_id": BARN, "name": "Willow", "status": "active", "owner_id": "wren",
                 "owner_user_id": "wren", "secondary_owner_ids": ["cora"], "removed_custodian_user_ids": ["fenced"]},
            ])
            await check(db)
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(go())


def _event(**over):
    base = {"id": f"ev_{uuid.uuid4().hex[:8]}", "event_type": "task.completed", "category": "medication",
            "barn_id": BARN, "tenant_id": "default", "task_id": "t1", "subject_horse_ids": ["comet", "willow"],
            "payload_snapshot": {"title": "Bute for Comet and Willow", "outcome": "done"}, "occurred_at": _iso(hours=1)}
    base.update(over)
    return base


async def _bell(db, uid, event):
    await notifications._deliver_inbox(db, uid, event)
    return await db.notifications.find_one({"user_id": uid, "event_id": event["id"]}, {"_id": 0})


def test_willows_owner_a_fellow_member_gets_the_generic_title():
    async def check(db):
        event = _event()
        await db.task_events.insert_one(dict(event))
        wren = await _bell(db, "wren", event)
        assert wren["title"] == "Medication task for Willow"
        assert wren["summary"] == "Medication task for Willow marked done"
        assert wren["subject_horse_ids"] == ["willow"] and wren[scope.SCOPED] == scope.GENERIC
        assert "Comet" not in str(wren) and "Bute" not in str(wren)
        olive = await _bell(db, "olive", event)
        assert olive["summary"] == "Medication task for Comet marked done" and olive["subject_horse_ids"] == ["comet"]
    _world(check)


def test_staff_and_a_co_owner_of_every_horse_read_the_tasks_own_words():
    async def check(db):
        event = _event()
        for uid in ("mia", "cora"):
            row = await _bell(db, uid, event)
            assert row["title"] == "Bute for Comet and Willow", uid
            assert row["summary"] == "Bute for Comet and Willow marked done", uid
            assert row["subject_horse_ids"] == ["comet", "willow"] and row[scope.SCOPED] == scope.FULL, uid
    _world(check)


def test_a_single_owner_task_reads_as_today():
    async def check(db):
        row = await _bell(db, "olive", _event(subject_horse_ids=["comet"], payload_snapshot={"title": "Bute", "outcome": "done"}))
        assert (row["title"], row["summary"], row["subject_horse_ids"]) == ("Bute", "Bute marked done", ["comet"])
    _world(check)


def test_staff_fenced_off_one_horse_and_a_person_from_another_barn_get_the_generic_words():
    async def check(db):
        event = _event()
        fenced = await _bell(db, "fenced", event)   # Willow's owner removed this manager (FD-27)
        assert fenced["title"] == "Medication task for Comet" and fenced["subject_horse_ids"] == ["comet"]
        away = await _bell(db, "away", event)       # another barn's manager, not a member of this one: reads no horse
        assert away["title"] == "Medication task" and away["subject_horse_ids"] == []
        assert away["summary"] == "Medication task marked done"
    _world(check)


def test_every_outcome_word_survives_the_generic_title():
    async def check(db):
        cases = [("task.completed", "partial", "Medication task for Willow partly done"),
                 ("task.completed", "issue", "Medication task for Willow: problem recorded"),
                 ("task.skipped", "refused", "Medication task for Willow — horse refused"),
                 ("task.skipped", None, "Medication task for Willow skipped"),
                 ("task.voided", None, "Completion of Medication task for Willow reverted"),
                 ("task.created", None, "Medication task for Willow scheduled"),
                 ("task.reassigned", None, "Medication task for Willow reassigned")]
        for event_type, outcome, words in cases:
            row = await _bell(db, "wren", _event(event_type=event_type,
                                                 payload_snapshot={"title": "Bute for Comet and Willow", "outcome": outcome}))
            assert row["summary"] == words, (event_type, outcome)
    _world(check)


def test_the_email_says_no_more_and_a_guardians_copy_reads_as_the_young_person():
    async def check(db):
        sent = []

        async def send(**kwargs):
            sent.append(kwargs)
        event = _event()
        await notifications._deliver_email(db, "wren", event, {"send": send}, to_email="wren@example.test")
        assert sent[-1]["subject"] == "EquineSync · Medication task for Willow marked done"
        assert "Comet" not in sent[-1]["html"] + sent[-1]["text"] and "Bute" not in sent[-1]["text"]
        await notifications._deliver_email(db, "mia", event, {"send": send}, to_email="mia@example.test")
        assert sent[-1]["subject"] == "EquineSync · Bute for Comet and Willow marked done"
        # Wren is 15: her guardian's copy stands for her, never for the barn's whole task.
        from core.minor_communication import AS_GUARDIAN_COPY, AS_RECIPIENT
        resolution = {"deliveries": [{"user_id": "wren", "address": "wren@example.test", "as": AS_RECIPIENT},
                                     {"user_id": "mum", "address": "mum@example.test", "as": AS_GUARDIAN_COPY},
                                     {"user_id": "nobody", "address": "n@example.test", "as": AS_GUARDIAN_COPY}],
                      "policy": {"applied": [{"user_id": "wren", "guardian_user_ids": ["mum"], "guardian_copies": ["mum"]}]}}
        scoped = {d["user_id"]: d["scope_user_ids"] for d in notifications._scoped_deliveries(resolution)}
        assert scoped == {"wren": ["wren"], "mum": ["wren"], "nobody": []}
        await db.users.insert_one({"id": "mum", "email": "mum@example.test", "full_name": "Mum", "role": "parent",
                                   "barn_id": "barn_far"})
        token = notifications._EMAIL_SCOPE.set(scoped["mum"])
        try:
            await notifications._deliver_email(db, "mum", event, {"send": send}, to_email="mum@example.test")
        finally:
            notifications._EMAIL_SCOPE.reset(token)
        assert sent[-1]["subject"] == "EquineSync · Medication task for Willow marked done"
    _world(check)


def test_older_bell_rows_are_decided_again_from_the_readers_access_now():
    async def check(db):
        event = _event()
        await db.task_events.insert_one(dict(event))
        older = {"event_id": event["id"], "event_type": "task.completed", "category": "medication",
                 "title": "Bute for Comet and Willow", "summary": "Bute for Comet and Willow marked done",
                 "subject_horse_ids": ["comet", "willow"]}
        rows = [{**older, "id": "r_wren", "user_id": "wren"},
                {**older, "id": "r_mia", "user_id": "mia"},
                {**older, "id": "r_mum", "user_id": "mum", "guardian_copy_for": "wren",
                 "title": "For Wren: Bute for Comet and Willow"},
                {**older, "id": "r_nocat", "user_id": "mia", "category": None},
                {**older, "id": "r_gone", "user_id": "mia", "event_id": "ev_gone"},
                {**older, "id": "r_now_full", "user_id": "cora", scope.SCOPED: scope.GENERIC,
                 "title": "Medication task for Comet", "summary": "Medication task for Comet marked done",
                 "subject_horse_ids": ["comet"]},
                {"id": "r_message", "user_id": "wren", "event_type": "message.received", "title": "Bute for Comet and Willow"}]
        out = {r["id"]: r for r in await scope.for_reader(db, rows, notifications._summarize)}
        assert (out["r_wren"]["title"], out["r_wren"]["summary"]) == ("Medication task for Willow",
                                                                      "Medication task for Willow marked done")
        assert out["r_wren"]["subject_horse_ids"] == ["willow"]
        assert out["r_mia"] == rows[1]                                   # staff: as it was
        assert out["r_mum"]["title"] == "For Wren: Medication task for Willow"
        assert out["r_nocat"] == rows[3]                                 # staff, decided from the event: as it was
        # The event is gone: the category's words, and no outcome (C58: never "done" when it can't be seen).
        assert (out["r_gone"]["title"], out["r_gone"]["summary"]) == ("Medication task", "Medication task")
        assert out["r_gone"]["subject_horse_ids"] == []
        assert out["r_now_full"]["title"] == "Bute for Comet and Willow"  # a co-owner of both now: the task's words
        assert out["r_message"] == rows[-1]                              # not a task event: not this rule
    _world(check)


def test_the_owner_digest_and_recap_keep_a_title_only_for_a_reader_of_every_horse():
    async def check(db):
        import owner_digest
        await db.task_events.insert_many([
            _event(payload_snapshot={"title": "Bute for Comet and Willow", "outcome": "done"}, occurred_at=_iso(hours=2)),
            _event(category="vet", subject_horse_ids=["comet", "willow"], occurred_at=_iso(hours=3),
                   payload_snapshot={"title": "Spring jabs, call Mrs Smith", "outcome": "done"}),
        ])
        wren = await owner_digest.build_digest_for_owner(db, "wren", now=NOW)
        words = str(wren)
        assert "Willow received medication today." in words
        assert "Willow completed a vet visit today." in words
        assert "Bute" not in words and "Comet" not in words and "Smith" not in words
        cora = await owner_digest.build_digest_for_owner(db, "cora", now=NOW)   # co-owns both
        assert "Bute for Comet and Willow" in str(cora)
        recap = await owner_digest.build_weekly_recap_for_owner(db, "wren", now=NOW)
        assert "Smith" not in str(recap) and "Willow had a vet visit this week." in str(recap)
    _world(check)


def test_the_bell_list_route_says_no_more_than_the_reader_may_read():
    async def check(db):
        import httpx
        from fastapi import FastAPI
        event = _event()
        await db.task_events.insert_one(dict(event))
        await db.notifications.insert_one({"id": "n1", "user_id": "wren", "event_id": event["id"], "event_type": "task.completed",
                                           "category": "medication", "title": "Bute for Comet and Willow",
                                           "summary": "Bute for Comet and Willow marked done",
                                           "subject_horse_ids": ["comet", "willow"], "read_at": None, "created_at": _iso(minutes=5)})
        app = FastAPI()
        reader = {"id": "wren", "role": "horse_owner", "barn_id": BARN}
        app.include_router(notifications.build_router(db, lambda: reader, include_sms_webhooks=False), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
            items = (await api.get("/api/notifications")).json()["items"]
        assert [(n["title"], n["summary"]) for n in items] == [("Medication task for Willow",
                                                                "Medication task for Willow marked done")]
        assert "Comet" not in str(items)
    _world(check)


def test_a_provider_reads_only_the_horses_their_grants_name():
    async def check(db):
        await db.horse_access_grants.insert_one({"id": "g_vet", "horse_id": "comet", "barn_id": BARN,
                                                 "grant_type": "ledger_view", "category": "provider",
                                                 "grantee_user_id": "vet", "status": "active"})
        assert await scope.access(db, "vet", BARN, ["comet", "willow"]) == (False, {"comet"})
        words = await scope.words_for(db, _event(), ["vet"])
        assert words == {"full": False, "title": "Medication task for Comet", "horse_ids": ["comet"]}
    _world(check)


def test_a_guardians_copy_is_never_raised_back_to_the_tasks_own_words():
    """Lead's review: a guardian's generic copy is not upgraded when the young person's access widens, since whether the
    guardian still guards them is not re-checked here."""
    async def check(db):
        event = _event()
        await db.task_events.insert_one(dict(event))
        await db.horses.update_one({"id": "comet"}, {"$push": {"secondary_owner_ids": "wren"}})   # Wren now co-owns both
        row = {"id": "r_mum", "user_id": "mum", "guardian_copy_for": "wren", "event_id": event["id"],
               "event_type": "task.completed", "category": "medication", scope.SCOPED: scope.GENERIC,
               "title": "For Wren: Medication task for Willow", "summary": "Medication task for Willow marked done",
               "subject_horse_ids": ["willow"]}
        [out] = await scope.for_reader(db, [row], notifications._summarize)
        assert out == row
        own = {**row, "id": "r_wren", "user_id": "wren", "title": "Medication task for Willow"}
        own.pop("guardian_copy_for")
        [mine] = await scope.for_reader(db, [own], notifications._summarize)
        assert mine["title"] == "Bute for Comet and Willow"   # her own row is raised: she reads both now
    _world(check)


def test_a_guardian_stands_only_for_the_young_people_they_got_a_copy_for():
    """Lead's review: an allowlisted 13-17 recipient's entry names guardians but gives them no copy, so a guardian's email
    for an under-13 sibling must not read as for the teen too."""
    from core.minor_communication import AS_GUARDIAN_IN_PLACE
    resolution = {"deliveries": [{"user_id": "mum", "address": "mum@example.test", "as": AS_GUARDIAN_IN_PLACE}],
                  "policy": {"applied": [{"user_id": "teen", "rule": "guardian_copy", "outcome": "notice_allowlisted",
                                          "guardian_user_ids": ["mum"]},
                                         {"user_id": "kid", "rule": "guardian_only", "outcome": "guardians_in_place",
                                          "guardian_user_ids": ["mum"], "guardian_copies": ["mum"]}]}}
    assert notifications._scoped_deliveries(resolution)[0]["scope_user_ids"] == ["kid"]


def _guardian_resolution(monkeypatch):
    from core import minor_communication
    from core.minor_communication import AS_GUARDIAN_COPY

    async def resolve(db, *, channel, recipient_user_ids, source, template=None, actor_user=None, request=None):
        return {"deliveries": [{"user_id": "mum", "address": "mum@example.test", "as": AS_GUARDIAN_COPY}], "held": [],
                "policy": {"applied": [{"user_id": "wren", "rule": "guardian_copy", "guardian_user_ids": ["mum"],
                                        "guardian_copies": ["mum"]}]}}
    monkeypatch.setattr(minor_communication, "resolve_delivery_recipients", resolve)


def _dispatch_records_the_email_scope(monkeypatch, comms):
    monkeypatch.setenv("COMMS_FEATURES", comms)
    _guardian_resolution(monkeypatch)
    seen = []

    async def fake_email(_db, uid, event, _mailer, to_email=None):
        seen.append((uid, notifications._EMAIL_SCOPE.get()))
        return "accepted"
    monkeypatch.setattr(notifications, "_deliver_email", fake_email)

    async def check(db):
        await db.users.update_one({"id": "mum"}, {"$set": {"id": "mum"}}, upsert=True)
        # A skipped critical dose: an event the default settings email (as the dispatch ledger tests use).
        await db.task_events.insert_one(dict(_event(event_type="task.skipped", payload_snapshot={
            "title": "Bute for Comet and Willow", "priority": "critical"})))
        await notifications.drain_once(db)
    _world(check)
    return seen


def test_the_dispatcher_hands_each_email_its_scope_with_the_ledger_on(monkeypatch):
    """Lead's review: the wiring itself, through drain_once and _ledgered_email: the guardian's email is decided as Wren."""
    assert ("mum", ["wren"]) in _dispatch_records_the_email_scope(monkeypatch, "dispatch_ledger")


def test_the_dispatcher_hands_each_email_its_scope_with_the_ledger_off(monkeypatch):
    assert ("mum", ["wren"]) in _dispatch_records_the_email_scope(monkeypatch, "")


def test_an_owner_who_is_not_a_member_of_the_barn_reads_no_horse():
    """Lead's review: Willow's owner on record, home barn elsewhere and no membership in this barn, reads no horse."""
    async def check(db):
        await db.users.update_one({"id": "wren"}, {"$set": {"barn_id": "barn_far"}})
        row = await _bell(db, "wren", _event())
        assert (row["title"], row["subject_horse_ids"]) == ("Medication task", [])
    _world(check)


def test_a_member_acts_in_the_events_barn_with_that_memberships_role():
    """A horse owner at home who manages this barn through a membership is barn staff here."""
    async def check(db):
        await db.users.update_one({"id": "away"}, {"$set": {"role": "horse_owner"}})
        await db.account_memberships.insert_one({"user_id": "away", "barn_id": BARN, "role": "barn_manager",
                                                 "membership_status": "active", "account_type": "facility"})
        row = await _bell(db, "away", _event())
        assert row["title"] == "Bute for Comet and Willow" and row[scope.SCOPED] == scope.FULL
    _world(check)


def test_an_access_read_that_fails_gives_the_generic_words(monkeypatch):
    async def check(db):
        from core import barn_scope

        async def broken(*_a, **_k):
            raise RuntimeError("the read failed")
        monkeypatch.setattr(barn_scope, "own_horse_ids", broken)
        row = await _bell(db, "olive", _event(subject_horse_ids=["comet"], payload_snapshot={"title": "Bute", "outcome": "done"}))
        assert (row["title"], row["subject_horse_ids"]) == ("Medication task", [])
    _world(check)


async def _as(db, uid, router_of, path):
    import httpx
    from fastapi import FastAPI
    user = await db.users.find_one({"id": uid}, {"_id": 0})
    app = FastAPI()
    app.include_router(router_of(lambda: user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
        return await api.get(path)


def test_the_horse_timeline_keeps_a_shared_tasks_own_title_from_another_owner():
    """The lead's follow-up to #1543: Willow's owner opening Willow's timeline does not read "Bute for Comet and
    Willow"; the category's label stands in (CuratedTimeline.jsx). A co-owner of both, and a single-horse task, keep it."""
    import task_engine

    async def check(db):
        # The engine copies the task's own payload into the snapshot (emit_event); an ad hoc payload can repeat the
        # title or name the other horse (CodeRabbit on #1562).
        shared = _event(occurred_at=_iso(hours=2), payload_snapshot={
            "title": "Bute for Comet and Willow", "outcome": "done",
            "payload": {"title": "Bute for Comet and Willow", "instructions": "Comet 2 g, Willow 1 g"}})
        solo = _event(subject_horse_ids=["willow"], payload_snapshot={"title": "Bute", "outcome": "done"}, occurred_at=_iso(hours=1))
        await db.task_events.insert_many([dict(shared), dict(solo)])
        timeline = lambda u: task_engine.build_router(db, u)

        seen = {}

        async def titles(uid, horse):
            r = await _as(db, uid, timeline, f"/api/horses/{horse}/timeline")
            assert r.status_code == 200, r.text
            mine = [e for e in r.json()["items"] if e.get("id") in (shared["id"], solo["id"])]
            seen[uid] = {e["id"]: e for e in mine}
            return {e["id"]: (e.get("payload_snapshot") or {}).get("title") for e in mine}
        wren = await titles("wren", "willow")
        assert wren == {shared["id"]: None, solo["id"]: "Bute"}
        assert "payload" not in seen["wren"][shared["id"]]["payload_snapshot"]   # nor the task's own payload
        assert "Comet" not in str(seen["wren"][shared["id"]]) and "Bute" not in str(seen["wren"][shared["id"]])
        olive = await titles("olive", "comet")
        assert olive == {shared["id"]: None}
        cora = await titles("cora", "willow")
        assert cora[shared["id"]] == "Bute for Comet and Willow"
        assert seen["cora"][shared["id"]]["payload_snapshot"]["payload"]["instructions"] == "Comet 2 g, Willow 1 g"
    _world(check)


def test_upcoming_keeps_a_shared_tasks_own_title_from_another_owner():
    from routes import owner as owner_routes

    async def check(db):
        soon = (NOW + timedelta(days=2)).isoformat()
        await db.tasks.insert_many([
            {"id": "t_shared", "barn_id": BARN, "linked_horse_ids": ["comet", "willow"], "category": "vet",
             "status": "scheduled", "scheduled_at": soon, "title": "Spring jabs, call Mrs Smith"},
            {"id": "t_solo", "barn_id": BARN, "linked_horse_ids": ["willow"], "category": "farrier",
             "status": "scheduled", "scheduled_at": soon, "title": "Willow's new shoes"}])
        upcoming = lambda u: owner_routes.build_router(db=db, get_current_user=u)

        async def titles(uid):
            r = await _as(db, uid, upcoming, "/api/owner/upcoming")
            assert r.status_code == 200, r.text
            return {t["id"]: t["title"] for t in r.json()}
        assert await titles("wren") == {"t_shared": "Vet visit", "t_solo": "Willow's new shoes"}
        assert (await titles("cora"))["t_shared"] == "Spring jabs, call Mrs Smith"
    _world(check)
