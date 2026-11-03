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
    async def find_one(self, q, _p=None):
        return {"teen": {"full_name": "Tia Rider"}, "kid": {"full_name": "Kit"}}.get(q.get("id"))


class _DB:
    def __init__(self):
        self.notifications = _Notifications()
        self.users = _Users()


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
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    return _DB()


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
    assert [r["user_id"] for r in world.notifications.rows] == ["teen", "mom"]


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
