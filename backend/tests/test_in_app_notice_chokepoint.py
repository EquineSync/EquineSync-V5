"""Founder C47 PR 2: every in-app notification row is created through
core/in_app_notices.py, and with C47 on a minor's row carries their guardians.

The source scan refuses any other creation of a notifications row (insert,
insert_many, a creating upsert), as the mailer scan does for email and SMS
(test_minor_delivery_recipient_rules.py). The routing tests use a small fake;
one test runs the real resolver on a real database."""
from __future__ import annotations

import asyncio
import os
import re
import uuid
from pathlib import Path

import pytest

from core import in_app_notices as notices

BACKEND = Path(__file__).resolve().parents[1]
_CREATE = re.compile(r"\.notifications\.(insert_one|insert_many|replace_one|bulk_write|find_one_and_update|find_one_and_replace)\(")
_UPDATE = re.compile(r"\.notifications\.update_one\(")
_ALIAS = re.compile(r"(\w+)\s*=\s*(?:getattr\(\s*\w+\s*,\s*[\"']notifications[\"']|\w+(?:\.\w+)*\.notifications\b(?!\.)|\w+\[\s*[\"']notifications[\"']\s*\])")


def _call_text(text: str, start: int) -> str:
    i, depth = start, 1
    while depth and i < len(text):
        depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(text[i], 0)
        i += 1
    return text[start:i]


def test_no_notification_row_is_created_outside_the_chokepoint():
    offenders = []
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith(("tests/", "scripts/")) or "__pycache__" in rel or rel == "core/in_app_notices.py":
            continue
        text = path.read_text(encoding="utf-8")
        for m in _CREATE.finditer(text):
            offenders.append(f"{rel}:{text.count(chr(10), 0, m.start()) + 1}")
        for m in _UPDATE.finditer(text):
            if "$setOnInsert" in _call_text(text, m.end()):
                offenders.append(f"{rel}:{text.count(chr(10), 0, m.start()) + 1} (creating upsert)")
        # The collection held in a name and written through it (review, 3 Nov).
        for m in _ALIAS.finditer(text):
            name = m.group(1)
            for w in re.finditer(rf"\b{re.escape(name)}\.(insert_one|insert_many|update_one|replace_one|bulk_write)\(", text):
                offenders.append(f"{rel}:{text.count(chr(10), 0, w.start()) + 1} (through {name})")
    assert not offenders, f"create notification rows through core.in_app_notices: {offenders}"


def test_the_chokepoint_is_used_and_marking_read_stays_where_it_is():
    users = [p.relative_to(BACKEND).as_posix() for p in BACKEND.rglob("*.py")
             if "in_app_notices." in p.read_text(encoding="utf-8") and not p.relative_to(BACKEND).as_posix().startswith("tests/")]
    assert len(users) >= 45 and "notifications.py" in users          # the dispatcher's _deliver_inbox among them
    assert '"$set": {"read_at"' in (BACKEND / "notifications.py").read_text(encoding="utf-8")


# ------------------------------------------------------------------ the fake

class _Notifications:
    def __init__(self):
        self.rows = []

    async def insert_one(self, doc, **_kw):
        if any(r.get("_id", r.get("id")) == doc.get("_id", doc.get("id")) and doc.get("_id") for r in self.rows):
            raise AssertionError("duplicate key")
        self.rows.append(dict(doc))
        return type("R", (), {"inserted_id": doc.get("_id") or doc.get("id")})()

    async def insert_many(self, docs, **_kw):
        for d in docs:
            self.rows.append(dict(d))
        return type("R", (), {"inserted_ids": [d.get("id") for d in docs]})()

    async def update_one(self, flt, update, upsert=False, **_kw):
        key = flt.get("_id", flt.get("id"))
        if any(r.get("_id", r.get("id")) == key for r in self.rows):
            return type("R", (), {"upserted_id": None, "matched_count": 1})()
        if upsert:
            self.rows.append({**update["$setOnInsert"], "_id": key})
            return type("R", (), {"upserted_id": key, "matched_count": 0})()
        return type("R", (), {"upserted_id": None, "matched_count": 0})()


class _Users:
    def __init__(self):
        self.extra = {}

    async def find_one(self, q, _p=None):
        if q.get("id") in self.extra:
            return dict(self.extra[q["id"]])
        return {"teen": {"full_name": "Tia Rider"}, "kid": {"full_name": "Kit"}}.get(q.get("id"))


class _Rows:
    """A collection the C77 age check reads: find_one, and find(...).to_list with an $or of equalities."""

    def __init__(self):
        self.rows = []

    def _match(self, q):
        clauses = q.get("$or") or [q]
        return [r for r in self.rows if any(all(r.get(k) == v for k, v in c.items()) for c in clauses)]

    async def find_one(self, q, _p=None):
        found = self._match(q)
        return dict(found[0]) if found else None

    def find(self, q, _p=None):
        found = [dict(r) for r in self._match(q)]

        class _Cursor:
            async def to_list(self, _n):
                return found
        return _Cursor()


class _DB:
    def __init__(self):
        self.notifications = _Notifications()
        self.users = _Users()
        self.student_profiles = _Rows()
        self.riders = _Rows()

    def __getitem__(self, name):
        return getattr(self, name)


RESOLVED = {
    "teen": {"user_id": "teen", "rule": "guardian_copy", "guardian_user_ids": ["mom"]},
    "kid": {"user_id": "kid", "rule": "guardian_only", "guardian_user_ids": ["mom", "dad"]},
    "alone": {"user_id": "alone", "rule": "guardian_copy", "guardian_user_ids": []},
}


@pytest.fixture
def world(monkeypatch):
    from core import minor_communication

    async def resolve(_db, *, barn_id, user_ids):
        return [RESOLVED[u] for u in user_ids if u in RESOLVED]

    monkeypatch.setattr(minor_communication, "resolve_minor_recipients", resolve)
    from core import care_item_instructions
    STANDING_REFUSED.clear()

    async def stands(_db, uid, _minor, scope=None):
        return uid not in STANDING_REFUSED
    monkeypatch.setattr(care_item_instructions, "guardian_stands_for_minor", stands)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    return _DB()


STANDING_REFUSED = set()


def _doc(uid, nid="n1"):
    return {"_id": nid, "id": nid, "user_id": uid, "title": "Lesson moved", "event_type": "lesson.moved"}


def _readers(db):
    return sorted((r["user_id"], r["id"], r["title"], r.get("guardian_copy_for")) for r in db.notifications.rows)


def test_with_c47_off_every_row_is_written_as_given(world, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")
    asyncio.run(notices.insert_one(world, _doc("kid")))
    assert _readers(world) == [("kid", "n1", "Lesson moved", None)]


def test_an_adult_reader_is_unchanged(world):
    asyncio.run(notices.insert_one(world, _doc("adult")))
    assert _readers(world) == [("adult", "n1", "Lesson moved", None)]


def test_a_teen_keeps_the_row_and_their_guardian_gets_a_named_copy(world):
    asyncio.run(notices.insert_one(world, _doc("teen")))
    assert _readers(world) == [("mom", "n1:guardian:mom", "For Tia: Lesson moved", "teen"), ("teen", "n1", "Lesson moved", None)]


def test_an_under_13_is_not_a_reader_and_each_guardian_is(world):
    result = asyncio.run(notices.insert_one(world, _doc("kid")))
    assert _readers(world) == [("dad", "n1:guardian:dad", "For Kit: Lesson moved", "kid"),
                               ("mom", "n1:guardian:mom", "For Kit: Lesson moved", "kid")]
    assert result.inserted_id == "n1:guardian:dad"


def test_a_minor_with_no_guardian_who_may_receive_gets_nothing(world):
    asyncio.run(notices.insert_one(world, _doc("alone")))
    assert world.notifications.rows == []


def test_a_creating_upsert_is_routed_and_a_retry_adds_nothing(world):
    for _ in range(2):
        asyncio.run(notices.update_one(world, {"_id": "n1"}, {"$setOnInsert": _doc("teen")}, upsert=True))
    assert sorted(r["user_id"] for r in world.notifications.rows) == ["mom", "teen"]


def test_an_update_that_creates_nothing_is_passed_through(world):
    result = asyncio.run(notices.update_one(world, {"_id": "n1"}, {"$set": {"read_at": "now"}}))
    assert result.matched_count == 0 and world.notifications.rows == []


def test_insert_many_routes_each_row(world):
    asyncio.run(notices.insert_many(world, [_doc("adult", "a"), _doc("kid", "k"), _doc("alone", "x")]))
    assert sorted(r["id"] for r in world.notifications.rows) == ["a", "k:guardian:dad", "k:guardian:mom"]


# --------------------------------------------------- the real resolver, real Mongo

@pytest.mark.requires_mongo
def test_the_real_resolver_routes_a_teen_and_an_under_13(monkeypatch, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.mongo import mongo_client_kwargs
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    url = os.environ["MONGO_URL"]
    name = f"es_inapp_{uuid.uuid4().hex[:10]}"

    async def run():
        client = AsyncIOMotorClient(url, **mongo_client_kwargs(url))
        db = client[name]
        try:
            await db.users.insert_many([
                {"id": "teen", "full_name": "Tia Rider", "role": "rider", "barn_id": "b", "account_status": "active"},
                {"id": "kid", "full_name": "Kit", "role": "rider", "barn_id": "b", "account_status": "active"},
                {"id": "mom", "full_name": "Mo", "role": "parent", "barn_id": "b", "account_status": "active",
                 "birthdate": "1980-01-01", "minor_status": "adult"},
                {"id": "adult", "full_name": "Ada", "role": "horse_owner", "barn_id": "b", "account_status": "active",
                 "birthdate": "1980-01-01", "minor_status": "adult"}])
            await db.student_profiles.insert_many([
                {"id": "sp-t", "barn_id": "b", "user_id": "teen", "birthdate": "2011-05-01", "minor_status": "minor_13_to_17"},
                {"id": "sp-k", "barn_id": "b", "user_id": "kid", "birthdate": "2018-05-01", "minor_status": "under_13"}])
            await db.guardian_links.insert_many([
                {"id": f"gl-{s}", "barn_id": "b", "student_profile_id": s, "guardian_user_id": "mom", "status": "active",
                 "authority_scopes": ["COMMUNICATION"], "version": 1} for s in ("sp-t", "sp-k")])
            for uid in ("teen", "kid", "adult"):
                await notices.insert_one(db, {**_doc(uid, f"n-{uid}"), "barn_id": "b"})
            return sorted((r["user_id"], r["id"]) for r in await db.notifications.find({}, {"_id": 0}).to_list(20))
        finally:
            await client.drop_database(name)
            client.close()

    assert asyncio.run(run()) == [("adult", "n-adult"), ("mom", "n-kid:guardian:mom"), ("mom", "n-teen:guardian:mom"),
                                  ("teen", "n-teen")]


# ---------------------------------------- C47 off: a pure pass-through (lead, 3 Nov)

class _Recorder:
    """Records every call; any read other than the one write fails the test."""

    def __init__(self):
        self.calls = []
        self.results = {}

    def __getattr__(self, name):
        if name in ("insert_one", "insert_many", "update_one"):
            async def call(*args, **kwargs):
                self.calls.append((name, args, kwargs))
                self.results[name] = object()
                return self.results[name]
            return call
        raise AssertionError(f"unexpected notifications.{name}")


class _NoReads:
    def __getattr__(self, name):
        raise AssertionError(f"C47 off read db.{name}")


class _OffDB(_NoReads):
    def __init__(self):
        object.__setattr__(self, "notifications", _Recorder())


def test_with_c47_off_every_wrapper_is_the_raw_call_with_the_same_arguments_and_result(monkeypatch):
    from core import minor_communication
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def never(*_a, **_k):
        raise AssertionError("C47 off resolved a recipient")
    monkeypatch.setattr(minor_communication, "resolve_minor_recipients", never)
    db = _OffDB()
    doc, docs, session = _doc("kid"), [_doc("kid", "a"), _doc("teen", "b")], object()
    upsert = {"$setOnInsert": _doc("teen", "u")}

    async def run():
        return [await notices.insert_one(db, doc, session=session),
                await notices.insert_many(db, docs, ordered=False),
                await notices.update_one(db, {"_id": "u"}, upsert, upsert=True, session=session),
                await notices.update_one(db, {"id": "u"}, {"$set": {"read_at": "now"}})]
    results = asyncio.run(run())
    rec = db.notifications
    assert rec.calls == [("insert_one", (doc,), {"session": session}),
                         ("insert_many", (docs,), {"ordered": False}),
                         ("update_one", ({"_id": "u"}, upsert), {"upsert": True, "session": session}),
                         ("update_one", ({"id": "u"}, {"$set": {"read_at": "now"}}), {"upsert": False})]
    assert rec.calls[0][1][0] is doc and rec.calls[1][1][0] is docs and rec.calls[2][1][1] is upsert   # same objects
    assert results[0] is rec.results["insert_one"] and results[1] is rec.results["insert_many"]
    assert doc == _doc("kid") and docs == [_doc("kid", "a"), _doc("teen", "b")]                         # not changed


def test_a_rerouted_or_held_notice_leaves_one_ids_free_audit_row(world):
    world.audit_log = _Notifications()
    for uid, nid in (("teen", "t"), ("kid", "k"), ("alone", "x"), ("adult", "a")):
        asyncio.run(notices.insert_one(world, {**_doc(uid, nid), "barn_id": "b"}))
    rows = [(r["action"], r["metadata"]) for r in world.audit_log.rows]
    assert rows == [("minor_communication.in_app_notice_routed", {"event_type": "lesson.moved", "outcome": o, "guardian_copies": n})
                    for o, n in (("guardian_copied", 1), ("guardian_only", 2), ("held_no_guardian", 0))]
    # Not the row's own random id: "dad" is hex.
    text = str([{k: v for k, v in r.items() if k != "id"} for r in world.audit_log.rows])
    assert not any(u in text for u in ("teen", "kid", "alone", "mom", "dad"))



# ------------------------------------------------------------ review fixes (3 Nov)

def test_a_guardian_whose_link_does_not_stand_gets_no_copy(world):
    STANDING_REFUSED.add("dad")                       # e.g. a disputed or restricted link
    asyncio.run(notices.insert_one(world, _doc("kid")))
    assert [r["user_id"] for r in world.notifications.rows] == ["mom"]
    STANDING_REFUSED.add("mom")
    world.notifications.rows.clear()
    asyncio.run(notices.insert_one(world, _doc("teen", "t2")))
    assert world.notifications.rows == []             # no guardian stands: nothing, never the teen alone


def test_a_writer_that_routed_its_own_rows_is_written_as_given(world):
    asyncio.run(notices.insert_one(world, _doc("kid"), already_routed=True))
    asyncio.run(notices.update_one(world, {"_id": "u"}, {"$setOnInsert": _doc("teen", "u")}, upsert=True, already_routed=True))
    asyncio.run(notices.insert_many(world, [_doc("kid", "m")], already_routed=True))
    assert sorted(r["user_id"] for r in world.notifications.rows) == ["kid", "kid", "teen"]


def test_message_notices_are_already_routed_by_the_message_rules():
    import notifications
    assert notifications._message_event({"event_type": "message.received"})
    assert not notifications._message_event({"event_type": "task.completed"})


def test_copies_are_written_first_in_the_callers_session_without_the_minors_link(world):
    calls = []
    real_update, real_insert = world.notifications.update_one, world.notifications.insert_one

    async def update_one(flt, update, upsert=False, **kw):
        calls.append(("copy", flt.get("_id"), kw.get("session")))
        return await real_update(flt, update, upsert=upsert)

    async def insert_one(doc, **kw):
        calls.append(("own", doc.get("id"), kw.get("session")))
        return await real_insert(doc)
    world.notifications.update_one, world.notifications.insert_one = update_one, insert_one
    session = object()
    asyncio.run(notices.insert_one(world, {**_doc("teen"), "link": "/me/testimonial-consents", "link_label": "Open"},
                                   session=session))
    assert calls == [("copy", "n1:guardian:mom", session), ("own", "n1", session)]
    copy_row = next(r for r in world.notifications.rows if r["user_id"] == "mom")
    assert "link" not in copy_row and "link_label" not in copy_row


def test_a_retry_after_the_minors_row_landed_still_leaves_the_copies(world):
    asyncio.run(notices.insert_one(world, _doc("teen")))
    with pytest.raises(AssertionError, match="duplicate key"):    # the caller's "already told" path
        asyncio.run(notices.insert_one(world, _doc("teen")))
    assert sorted(r["id"] for r in world.notifications.rows) == ["n1", "n1:guardian:mom"]


def test_copy_ids_are_stable_for_an_upsert_keyed_on_other_fields_and_for_an_id_only_row(world):
    flt = {"event_id": "e1", "user_id": "kid", "event_type": "break_glass.used"}
    for _ in range(2):
        asyncio.run(notices.update_one(world, flt, {"$setOnInsert": {"id": uuid.uuid4().hex, "user_id": "kid",
                                                                     "title": "Access used"}}, upsert=True))
    assert len(world.notifications.rows) == 2 and len({r["id"] for r in world.notifications.rows}) == 2
    world.notifications.rows.clear()
    asyncio.run(notices.insert_one(world, {"id": "only-id", "user_id": "kid", "title": "T"}))
    assert sorted(r["id"] for r in world.notifications.rows) == ["only-id:guardian:dad", "only-id:guardian:mom"]


def test_the_scan_sees_a_collection_held_in_a_name():
    import importlib
    scan = importlib.import_module("test_in_app_notice_chokepoint")
    sample = 'coll = getattr(db, "notifications", None)\nawait coll.insert_one(row)\n'
    names = [m.group(1) for m in scan._ALIAS.finditer(sample)]
    assert names == ["coll"]


# --------------------------- callers that record delivery see a held notice (lead, 3 Nov)

def test_outcome_tells_a_caller_whether_the_row_was_held_or_went_to_guardians_only(world):
    assert notices.outcome(asyncio.run(notices.insert_one(world, _doc("alone", "x")))) == notices.HELD
    assert notices.outcome(asyncio.run(notices.insert_one(world, _doc("kid", "k")))) == notices.GUARDIAN_ONLY
    assert notices.outcome(asyncio.run(notices.insert_one(world, _doc("teen", "t")))) is None
    assert notices.outcome(asyncio.run(notices.update_one(world, {"_id": "u"}, {"$setOnInsert": _doc("alone", "u")},
                                                          upsert=True))) == notices.HELD


def test_direct_inbox_projection_respects_the_callers_verified_guardians(world, monkeypatch):
    for uid, verified, direct in (
        ("adult", set(), True), ("alone", set(), False),
        ("teen", set(), False), ("teen", {"mom"}, True),
        ("kid", {"mom", "dad"}, False),
    ):
        assert asyncio.run(notices.direct_inbox_available(world, _doc(uid), notified_guardians=verified)) is direct
    monkeypatch.delenv("COMMS_FEATURES")
    assert asyncio.run(notices.direct_inbox_available(world, _doc("kid"), notified_guardians=set()))
    assert world.notifications.rows == []


class _Attempts:
    def __init__(self, row):
        self.row = row

    async def update_one(self, query, update, **_kw):
        cond = query.get("delivery.in_app.status")
        if cond and self.row["delivery"]["in_app"]["status"] == cond.get("$ne"):
            return
        for key, value in update["$set"].items():
            node = self.row
            *path, last = key.split(".")
            for part in path:
                node = node.setdefault(part, {})
            node[last] = value

    async def find_one(self, _q, *_a, **_k):
        return self.row


class _Invoices:
    async def update_one(self, *_a, **_k):
        return None


@pytest.mark.parametrize("payer,status", [("alone", "held"), ("kid", "guardian_copies"), ("adult", "created")])
def test_an_invoice_notice_held_for_a_minor_is_recorded_as_held_not_created(world, payer, status):
    from core import invoice_notices
    attempt = {"_id": "att-1", "invoice_id": "inv-1", "barn_id": "b", "request_id": "r-1",
               "notification": {"_id": "invoice-notice:att-1", "id": "invoice-notice:att-1", "barn_id": "b", "user_id": payer,
                                "event_id": "inv-1", "invoice_notice_attempt": "att-1", "title": "Invoice sent"},
               "delivery": {"inbox": False, "emails": 0, "in_app": {"status": "pending"}, "email": {"status": "pending"}}}
    world.invoice_notice_attempts = _Attempts(attempt)
    world.invoices = _Invoices()
    recorded = asyncio.run(invoice_notices.inbox(world, attempt))
    assert recorded["status"] == status
    assert attempt["delivery"]["inbox"] is (status == "created")
    assert ("notification_id" in recorded) is (status == "created")


# ------------------- founder C77 (3 Nov 17:06Z): account and billing notices reach an unknown-age account holder

@pytest.mark.parametrize("category,kept", [("billing", True), ("trainer_packages", True), ("account", True),
                                           ("training", False), ("providers", False), (None, False)])
def test_an_unknown_age_rider_with_no_guardian_gets_only_account_and_billing_notices(world, category, kept):
    RESOLVED["noage"] = {"user_id": "noage", "rule": "guardian_only", "minor_status": "unknown", "guardian_user_ids": []}
    world.audit_log = _Notifications()
    try:
        result = asyncio.run(notices.insert_one(world, {**_doc("noage"), "category": category}))
    finally:
        RESOLVED.pop("noage")
    assert [r["user_id"] for r in world.notifications.rows] == (["noage"] if kept else [])
    assert notices.outcome(result) == (None if kept else notices.HELD)
    outcome = world.audit_log.rows[0]["metadata"]["outcome"]
    assert outcome == ("account_notice_unknown_age" if kept else "held_no_guardian")


def test_the_c77_list_is_closed_and_a_known_minor_is_never_let_through(world):
    assert notices.ACCOUNT_AND_BILLING_CATEGORIES == frozenset({"account", "billing", "trainer_packages"})
    asyncio.run(notices.insert_one(world, {**_doc("alone"), "category": "billing"}))   # a known 13-17 with no guardian
    assert world.notifications.rows == []


_NOAGE = {"user_id": "noage", "rule": "guardian_only", "minor_status": "unknown", "guardian_user_ids": []}


@pytest.mark.parametrize("status", ["under_13", "minor_13_to_17"])
def test_a_known_minor_with_no_guardian_never_gets_a_billing_notice(world, status):
    """Review: the gate is the recorded age, not the rule; an under-13 and a 13-17 are held either way."""
    RESOLVED["known"] = {"user_id": "known", "rule": "guardian_only" if status == "under_13" else "guardian_copy",
                         "minor_status": status, "guardian_user_ids": []}
    try:
        result = asyncio.run(notices.insert_one(world, {**_doc("known"), "category": "billing"}))
    finally:
        RESOLVED.pop("known")
    assert world.notifications.rows == [] and notices.outcome(result) == notices.HELD


@pytest.mark.parametrize("where", ["profile_status", "profile_birthdate", "linked_profile", "rider_age", "rider_linked_profile",
                                   "account_birthdate"])
def test_unknown_only_by_folding_is_not_no_age_on_file(world, where):
    """Review: the resolver folds a recorded 13-17 profile and an unknown account into unknown (the protective
    direction). C77 lets a billing notice through only when no record anywhere holds an age."""
    world.users.extra["noage"] = {"id": "noage", "role": "rider", "minor_status": "unknown"}
    if where == "profile_status":
        world.student_profiles.rows.append({"id": "sp", "linked_user_id": "noage", "minor_status": "minor_13_to_17"})
    elif where == "profile_birthdate":
        world.student_profiles.rows.append({"id": "sp", "user_id": "noage", "birthdate": "2012-01-01"})
    elif where == "linked_profile":
        world.users.extra["noage"]["student_profile_id"] = "sp-own"
        world.student_profiles.rows.append({"id": "sp-own", "minor_status": "minor_13_to_17"})
    elif where == "rider_age":
        world.riders.rows.append({"id": "r1", "user_id": "noage", "age": 15})
    elif where == "rider_linked_profile":     # re-check: the age sits only on the profile a rider row links
        world.riders.rows.append({"id": "r1", "user_id": "noage", "student_profile_id": "sp-r"})
        world.student_profiles.rows.append({"id": "sp-r", "minor_status": "minor_13_to_17"})
    else:
        world.users.extra["noage"]["birthdate"] = "2012-01-01"
    RESOLVED["noage"] = _NOAGE
    world.audit_log = _Notifications()
    try:
        result = asyncio.run(notices.insert_one(world, {**_doc("noage"), "category": "billing"}))
    finally:
        RESOLVED.pop("noage")
    assert world.notifications.rows == [] and notices.outcome(result) == notices.HELD
    assert world.audit_log.rows[0]["metadata"]["outcome"] == "held_no_guardian"


def test_the_age_check_fails_closed(world):
    async def broken(*_a, **_k):
        raise RuntimeError("read failed")
    world.riders.find = None          # a find that cannot run
    world.student_profiles.find_one = broken
    world.users.extra["noage"] = {"id": "noage", "role": "rider", "student_profile_id": "sp"}
    RESOLVED["noage"] = _NOAGE
    try:
        asyncio.run(notices.insert_one(world, {**_doc("noage"), "category": "billing"}))
    finally:
        RESOLVED.pop("noage")
    assert world.notifications.rows == []


def test_c77_through_an_upsert_audits_once_and_through_insert_many(world):
    RESOLVED["noage"] = _NOAGE
    world.audit_log = _Notifications()
    try:
        for _ in range(2):            # a replay creates nothing and leaves no second audit row
            asyncio.run(notices.update_one(world, {"_id": "u"}, {"$setOnInsert": {**_doc("noage", "u"), "category": "billing"}},
                                           upsert=True))
        asyncio.run(notices.insert_many(world, [{**_doc("noage", "m1"), "category": "trainer_packages"},
                                                {**_doc("noage", "m2"), "category": "training"}]))
    finally:
        RESOLVED.pop("noage")
    assert sorted(r["id"] for r in world.notifications.rows if "id" in r) == ["m1", "u"]
    assert [r["metadata"]["outcome"] for r in world.audit_log.rows] == [
        "account_notice_unknown_age", "account_notice_unknown_age", "held_no_guardian"]


@pytest.mark.requires_mongo
def test_the_real_resolver_holds_a_recorded_teen_folded_to_unknown(monkeypatch, _require_mongo):
    """Review, on real Mongo: an account holding unknown with a 13-17 profile that names it, or one its rider row links
    (no birthdate anywhere), gets no billing notice alone; a rider with no age anywhere does (C77)."""
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.mongo import mongo_client_kwargs
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    url = os.environ["MONGO_URL"]
    name = f"es_inapp_{uuid.uuid4().hex[:10]}"

    async def run():
        client = AsyncIOMotorClient(url, **mongo_client_kwargs(url))
        db = client[name]
        try:
            await db.users.insert_many([
                {"id": "folded", "full_name": "Fo Ld", "role": "rider", "barn_id": "b", "account_status": "active",
                 "minor_status": "unknown"},
                {"id": "viarider", "full_name": "Vi A", "role": "rider", "barn_id": "b", "account_status": "active",
                 "minor_status": "unknown"},
                {"id": "noage", "full_name": "No Age", "role": "rider", "barn_id": "b", "account_status": "active"}])
            await db.student_profiles.insert_many([
                {"id": "sp-f", "barn_id": "b", "linked_user_id": "folded", "minor_status": "minor_13_to_17"},
                {"id": "sp-r", "barn_id": "b", "minor_status": "minor_13_to_17"}])
            await db.riders.insert_one({"id": "r-1", "barn_id": "b", "user_id": "viarider", "student_profile_id": "sp-r"})
            for uid in ("folded", "viarider", "noage"):
                await notices.insert_one(db, {**_doc(uid, f"n-{uid}"), "barn_id": "b", "category": "billing"})
            return sorted(r["user_id"] for r in await db.notifications.find({}, {"_id": 0}).to_list(20))
        finally:
            await client.drop_database(name)
            client.close()

    assert asyncio.run(run()) == ["noage"]
