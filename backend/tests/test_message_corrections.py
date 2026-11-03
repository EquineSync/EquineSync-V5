"""FF-28-R011: a sent message can be corrected by its author with every
version kept, original first, and a correction never touches the records the
message is about.

Real MongoDB, behind COMMS_FEATURES=message_corrections. Messages are written
through the real send path (core.provider_messaging.compose_message), so the
minor rules have already shaped the recipients the correction re-checks.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core.mongo import mongo_client_kwargs
from test_broadcast_audiences import BARN, user, world

LINKED = {
    "invoices": [{"id": "inv-1", "barn_id": BARN, "status": "draft", "total_cents": 12000, "owner_id": "owner-1"}],
    "care_change_requests": [{"id": "care-1", "barn_id": BARN, "horse_id": "h-1", "status": "pending"}],
    "attendance": [{"id": "att-1", "barn_id": BARN, "lesson_id": "l-1", "status": "unconfirmed"}],
    "requests": [{"id": "req-1", "barn_id": BARN, "status": "open", "horse_id": "h-1"}],
}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", "message_corrections,minor_sender_policy")
    audits = []

    async def keep_audit(**kwargs):
        audits.append(kwargs)
    monkeypatch.setattr("core.audit.record", keep_audit)

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_message_corrections_test_" + uuid.uuid4().hex]
            try:
                seed = world()
                seed["users"].append(user("dad-1", "parent"))
                # The V1.1 safeguarding gate needs each student's age on file and
                # resolves students from riders rows too, which this file has no use for.
                seed.pop("riders")
                for sp, born in zip(seed["student_profiles"], ("2011-05-01", "2018-05-01")):
                    sp["birthdate"] = born
                seed.update({k: [dict(r) for r in v] for k, v in LINKED.items()})
                seed["barns"] = [{"id": BARN, "name": "Cedar Barn", "status": "active"}]
                for name, rows in seed.items():
                    await db[name].insert_many([dict(r) for r in rows])
                acting = {"user": None}
                from routes.operations import build_router

                async def list_collection(coll, query=None, sort_field=None, limit=500):
                    return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)
                app = FastAPI()
                app.include_router(build_router(
                    db=db, get_current_user=lambda: dict(acting["user"]), list_collection=list_collection,
                    clean=lambda d: {k: v for k, v in d.items() if k != "_id"}, new_id=lambda: uuid.uuid4().hex), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    def as_(uid):
                        acting["user"] = next(u for u in seed["users"] if u["id"] == uid)
                        return api
                    await scenario(db, as_, seed, audits)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def compose(db, seed, sender, **doc):
    from core.provider_messaging import compose_message
    author = next(u for u in seed["users"] if u["id"] == sender)
    body = {"subject": "Saturday lesson", "body": "Lesson moves to 10am.", "visibility": "owner_visible", **doc}
    sent = await compose_message(db, author, body, None, new_id=lambda: "msg-" + uuid.uuid4().hex[:8])
    return sent["id"]


async def correct(api, mid, body="Lesson moves to 11am.", expected=1, request_id="cor-000001", reason=None):
    payload = {"body": body, "expected_version": expected, "request_id": request_id}
    if reason is not None:
        payload["reason"] = reason
    return await api.post(f"/api/messages/{mid}/corrections", json=payload)


async def snapshot(db):
    out = {}
    for name in sorted(await db.list_collection_names()):
        if name != "messages":
            out[name] = await db[name].find({}, {"_id": 0}).sort("id", 1).to_list(500)
    return out


def test_the_author_corrects_and_every_version_stays_visible_original_first(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        await db.messages.update_one({"id": mid}, {"$push": {"read_by": {"user_id": "owner-1", "name": "Owner-1", "at": "2026-10-27T09:00:00+00:00"}}})
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store, private"
        out = r.json()
        assert out["body"] == "Lesson moves to 11am." and out["correction_version"] == 2
        assert [(v["version"], v["body"], v["reason"]) for v in out["correction_versions"]] == [
            (1, "Lesson moves to 10am.", None), (2, "Lesson moves to 11am.", "Wrong time")]
        assert out["correction_versions"][0]["at"] == before["created_at"]
        assert all(set(v) == {"version", "body", "at", "reason"} for v in out["correction_versions"])
        after = await db.messages.find_one({"id": mid}, {"_id": 0})
        changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
        assert changed == {"body", "correction_version", "corrected_at", "correction_versions", "correction_requests"}
        assert after["correction_requests"] == [{"request_id": "cor-000001", "version": 2}] and "correction_requests" not in out
        assert after["read_by"] == before["read_by"] and after["from_user_id"] == "trainer-1"
        third = await correct(as_("trainer-1"), mid, body="Lesson moves to 11:30am.", expected=2, request_id="cor-000002")
        assert third.status_code == 200, third.text
        assert [v["version"] for v in third.json()["correction_versions"]] == [1, 2, 3]
        assert third.json()["correction_versions"][0]["body"] == "Lesson moves to 10am."
        assert [a["action"] for a in audits if a["action"] == "message.corrected"] == ["message.corrected"] * 2
        assert all("body" not in (a.get("metadata") or {}) for a in audits)
    on_mongo(scenario)


def test_a_correction_never_touches_the_linked_invoice_request_care_change_or_attendance(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "mgr", to_user_id="owner-1", subject="Invoice ready")
        links = {"invoice_id": "inv-1", "request_id": "req-1", "care_change_request_id": "care-1", "attendance_id": "att-1", "horse_id": "h-1"}
        await db.messages.update_one({"id": mid}, {"$set": links})
        before = await snapshot(db)
        r = await correct(as_("mgr"), mid, body="Approved: invoice paid, care change accepted, attendance confirmed.")
        assert r.status_code == 200, r.text
        assert await snapshot(db) == before
        row = await db.messages.find_one({"id": mid}, {"_id": 0})
        assert {k: row[k] for k in links} == links
    on_mongo(scenario)


def test_only_the_author_in_their_current_barn_can_correct(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        for uid in ("owner-1", "mgr", "far-owner"):
            assert (await correct(as_(uid), mid)).status_code == 404
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")
        author["barn_id"] = "barn-b"
        assert (await correct(as_("trainer-1"), mid)).status_code == 404
        author["barn_id"] = BARN
        author["account_status"] = "suspended"
        assert (await correct(as_("trainer-1"), mid)).status_code in {401, 403}
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


def test_the_inbox_offers_correction_only_on_the_authors_own_messages(on_mongo):
    async def scenario(db, as_, seed, audits):
        mine = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        theirs = await compose(db, seed, "owner-1", to_user_id="trainer-1", subject="Re: lesson")
        assert (await correct(as_("trainer-1"), mine)).status_code == 200
        listed = {m["id"]: m for m in (await as_("trainer-1").get("/api/messages")).json()}
        assert listed[mine]["can_correct"] is True and listed[theirs]["can_correct"] is False
        assert [v["version"] for v in listed[mine]["correction_versions"]] == [1, 2]
        assert all("request_id" not in v for v in listed[mine]["correction_versions"])
        assert "correction_requests" not in listed[mine]
        seen = {m["id"]: m for m in (await as_("owner-1").get("/api/messages")).json()}
        assert seen[mine]["can_correct"] is False and seen[mine]["body"] == "Lesson moves to 11am."
        assert seen[mine]["correction_versions"][0]["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


def test_switched_off_the_route_is_absent_and_the_inbox_carries_no_flag(on_mongo, monkeypatch):
    async def scenario(db, as_, seed, audits):
        from core import message_corrections
        from core.minor_communication import message_response_projection
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        stored = await db.messages.find_one({"id": mid}, {"_id": 0})
        row = message_response_projection(stored)
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")
        assert message_corrections.annotate(author, [stored], [dict(row)])[0]["can_correct"] is True
        monkeypatch.delenv("COMMS_FEATURES")
        assert (await correct(as_("trainer-1"), mid)).status_code == 404
        assert message_corrections.annotate(author, [stored], [dict(row)]) == [row]
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


def test_a_stale_version_or_a_concurrent_edit_is_refused_without_overwriting(on_mongo, monkeypatch):
    async def scenario(db, as_, seed, audits):
        from core import message_corrections
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        stale = await correct(as_("trainer-1"), mid, body="Lesson moves to noon.", request_id="cor-000002")
        assert stale.status_code == 409
        # Another write lands between the read and the compare-and-set.
        real = message_corrections._recheck_recipients

        async def interleave(db_, user_, actor, row, candidate, request):
            await real(db_, user_, actor, row, candidate, request)
            await db.messages.update_one({"id": mid}, {"$set": {"body": "Edited elsewhere."}})
        monkeypatch.setattr(message_corrections, "_recheck_recipients", interleave)
        raced = await correct(as_("trainer-1"), mid, body="Lesson moves to noon.", expected=2, request_id="cor-000003")
        assert raced.status_code == 409
        row = await db.messages.find_one({"id": mid})
        assert row["body"] == "Edited elsewhere." and row["correction_version"] == 2 and len(row["correction_versions"]) == 2
    on_mongo(scenario)


def test_a_version_race_without_a_body_change_is_refused(on_mongo, monkeypatch):
    async def scenario(db, as_, seed, audits):
        from core import message_corrections
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        real = message_corrections._recheck_recipients

        async def interleave(db_, user_, actor, row, candidate, request):
            await real(db_, user_, actor, row, candidate, request)
            await db.messages.update_one({"id": mid}, {"$set": {"correction_version": 2}})
        monkeypatch.setattr(message_corrections, "_recheck_recipients", interleave)
        assert (await correct(as_("trainer-1"), mid)).status_code == 409
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


def test_a_retry_returns_the_stored_correction_and_a_reused_id_is_refused(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        first = await correct(as_("trainer-1"), mid)
        again = await correct(as_("trainer-1"), mid)
        assert again.status_code == 200 and again.json() == first.json()
        assert len((await db.messages.find_one({"id": mid}))["correction_versions"]) == 2
        reused = await correct(as_("trainer-1"), mid, body="Something else.", expected=2)
        assert reused.status_code == 409
    on_mongo(scenario)


def test_an_unchanged_or_blank_correction_is_refused(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        assert (await correct(as_("trainer-1"), mid, body="Lesson moves to 10am.")).status_code == 422
        assert (await correct(as_("trainer-1"), mid, body="   ")).status_code == 422
        assert (await correct(as_("trainer-1"), mid, body="")).status_code == 422
        assert "correction_versions" not in await db.messages.find_one({"id": mid})
    on_mongo(scenario)


@pytest.mark.parametrize("marker", [
    {"inbox_root_id": "root-1"}, {"participant_reply_v1": True}, {"broadcast_id": "b-1"},
    {"formal_notice_id": "fn-1"}, {"communication_class": "formal_notice"}, {"deleted_at": "2026-10-01T00:00:00+00:00"},
    {"status": "discarded"},
])
def test_protected_and_formal_messages_cannot_be_corrected(on_mongo, marker):
    async def scenario(db, as_, seed, audits):
        from core import message_corrections
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        await db.messages.update_one({"id": mid}, {"$set": marker})
        assert (await correct(as_("trainer-1"), mid)).status_code == 409
        row = await db.messages.find_one({"id": mid}, {"_id": 0})
        assert row["body"] == "Lesson moves to 10am."
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")
        assert message_corrections.annotate(author, [row], [dict(row)])[0]["can_correct"] is False
    on_mongo(scenario)


TEEN = {"to_user_id": "teen-1", "participant_user_ids": ["teen-1", "aunt-1"], "guardian_user_ids": ["aunt-1"]}
ABOUT_TEEN = {**TEEN, "student_profile_id": "sp-teen"}


@pytest.mark.parametrize("addressed", [TEEN, ABOUT_TEEN], ids=["direct", "about_student"])
def test_a_message_to_a_minor_is_corrected_when_the_rules_still_hold(on_mongo, addressed):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **addressed)
        row = await db.messages.find_one({"id": mid})
        assert "aunt-1" in row["guardian_user_ids"]
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 200, r.text
        after = await db.messages.find_one({"id": mid})
        for key in ("guardian_user_ids", "participant_user_ids", "to_user_id"):
            assert after[key] == row[key]
    on_mongo(scenario)


def test_a_restriction_recorded_after_sending_blocks_the_correction(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **TEEN)
        await db.minor_contact_restrictions.insert_one({
            "id": "mcr-1", "barn_id": BARN, "student_profile_id": "sp-teen", "scope": "adult",
            "adult_user_id": "trainer-1", "guardian_user_id": "aunt-1", "status": "active"})
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 403, r.text
        assert r.json()["detail"]["code"] not in {"COMMUNICATION_BLOCKED", "RECIPIENTS_CHANGED"}
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


def test_a_revoked_guardian_blocks_the_correction_at_the_send_gate(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **ABOUT_TEEN)
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "revoked"}})
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "COMMUNICATION_BLOCKED", r.text
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
        assert any(a["action"] == "minor_communication.blocked" for a in audits)
    on_mongo(scenario)


@pytest.mark.parametrize("addressed", [TEEN, ABOUT_TEEN], ids=["direct", "about_student"])
def test_a_new_guardian_means_a_new_message_not_a_quiet_correction(on_mongo, addressed):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **addressed)
        await db.guardian_links.insert_one({
            "id": "gl-3", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "dad-1",
            "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1})
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "RECIPIENTS_CHANGED", r.text
        row = await db.messages.find_one({"id": mid})
        assert row["body"] == "Lesson moves to 10am." and "dad-1" not in row["guardian_user_ids"]
    on_mongo(scenario)


def test_the_version_count_is_bounded(on_mongo, monkeypatch):
    async def scenario(db, as_, seed, audits):
        from core import message_corrections
        monkeypatch.setattr(message_corrections, "MAX_VERSIONS", 3)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        assert (await correct(as_("trainer-1"), mid, body="Two.", request_id="cor-000001")).status_code == 200
        assert (await correct(as_("trainer-1"), mid, body="Three.", expected=2, request_id="cor-000002")).status_code == 200
        assert (await correct(as_("trainer-1"), mid, body="Four.", expected=3, request_id="cor-000003")).status_code == 409
    on_mongo(scenario)


def test_the_recipients_conversation_view_carries_every_version(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        before = (await as_("owner-1").get("/api/messages/conversation", params={"conversation_id": mid}))
        assert before.status_code == 200, before.text
        assert "correction" not in before.json()["messages"][0]
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        after = (await as_("owner-1").get("/api/messages/conversation", params={"conversation_id": mid}))
        assert after.status_code == 200, after.text
        shown = after.json()["messages"][0]
        assert shown["body"] == "Lesson moves to 11am."
        assert [v["body"] for v in shown["correction"]["versions"]] == ["Lesson moves to 10am.", "Lesson moves to 11am."]
        assert "request_id" not in str(shown["correction"])
        # A reply drafted against the first wording is now against an old version.
        assert after.json()["context_version"] != before.json()["context_version"]
    on_mongo(scenario)


def test_the_authors_own_conversation_view_carries_every_version(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "owner-1", to_user_id="trainer-1", participant_user_ids=["trainer-1"], visibility="direct")
        assert (await correct(as_("owner-1"), mid, body="Can we ride at 11am?")).status_code == 200
        view = await as_("owner-1").get("/api/messages/conversation", params={"conversation_id": mid})
        assert view.status_code == 200, view.text
        shown = view.json()["messages"][0]
        assert shown["author"]["is_self"] is True and shown["body"] == "Can we ride at 11am?"
        assert [v["version"] for v in shown["correction"]["versions"]] == [1, 2]
    on_mongo(scenario)


def test_the_staff_conversation_view_carries_every_version(client, isolated_app_database, monkeypatch):
    # The staff view only reads roots with a committed send command, so this
    # one goes through the full app and the canonical POST /messages.
    from test_ordinary_owner_messages import canonical_root, setup, staff_read
    from test_participant_inbox_reads import headers
    monkeypatch.setenv("COMMS_FEATURES", "message_corrections,minor_sender_policy")
    setup(isolated_app_database)
    root = canonical_root(client)
    fixed = client.post(f"/api/messages/{root}/corrections", headers=headers("trainer", "trainer"),
                        json={"body": "Corrected canonical root.", "expected_version": 1, "request_id": "cor-staff-0001"})
    assert fixed.status_code == 200, fixed.text
    view = staff_read(client, root)
    assert view.status_code == 200, view.text
    shown = view.json()["messages"][0]
    assert shown["body"] == "Corrected canonical root."
    assert [v["body"] for v in shown["correction"]["versions"]] == ["Synthetic existing canonical root.", "Corrected canonical root."]
    assert "correction_requests" not in view.text and "cor-staff-0001" not in view.text


def test_the_participant_inbox_shows_the_lineage_only_once_corrected():
    from core.participant_inbox import correction_lineage
    assert correction_lineage({"body": "x"}) is None
    assert correction_lineage({"correction_versions": [{"version": 1, "body": "x"}]}) is None
    row = {"corrected_at": "2026-10-27T10:00:00+00:00", "correction_versions": [
        {"version": 1, "body": "Lesson moves to 10am.", "at": "2026-10-27T09:00:00+00:00", "reason": None, "request_id": None},
        {"version": 2, "body": "Lesson moves to 11am.", "at": "2026-10-27T10:00:00+00:00", "reason": "Wrong time", "request_id": "cor-000001"}]}
    assert correction_lineage(row) == {"version": 2, "corrected_at": "2026-10-27T10:00:00+00:00", "versions": [
        {"version": 1, "body": "Lesson moves to 10am.", "at": "2026-10-27T09:00:00+00:00", "reason": None},
        {"version": 2, "body": "Lesson moves to 11am.", "at": "2026-10-27T10:00:00+00:00", "reason": "Wrong time"}]}


def test_an_acknowledgment_of_the_old_wording_does_not_count_for_the_correction(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        first = await as_("owner-1").post(f"/api/messages/{mid}/read")
        assert first.status_code == 200 and "version" not in first.json()["read_by"][0]
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        again = await as_("owner-1").post(f"/api/messages/{mid}/read")
        assert again.status_code == 200, again.text
        assert [(r["user_id"], r.get("version")) for r in again.json()["read_by"]] == [("owner-1", None), ("owner-1", 2)]
        repeat = await as_("owner-1").post(f"/api/messages/{mid}/read")
        assert len(repeat.json()["read_by"]) == 2 and "correction_requests" not in repeat.json()
    on_mongo(scenario)


def test_an_acknowledgment_racing_a_correction_is_refused(on_mongo):
    async def scenario(db, as_, seed, audits):
        from fastapi import HTTPException
        from core import provider_messaging
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")

        class Racing:
            """The correction lands after the acknowledgment read the row."""
            def __init__(self, inner):
                self.inner = inner

            def __getattr__(self, name):
                return getattr(self.inner, name)

            async def find_one(self, *args, **kwargs):
                row = await self.inner.find_one(*args, **kwargs)
                await self.inner.update_one({"id": mid}, {"$set": {"correction_version": 2}})
                return row

        class RacingDB:
            messages = Racing(db.messages)

            def __getitem__(self, name):      # every other collection reads through (C47: minor readers)
                return self.messages if name == "messages" else db[name]

            def __getattr__(self, name):
                return db[name]

        owner = next(u for u in seed["users"] if u["id"] == "owner-1")
        with pytest.raises(HTTPException) as refused:
            await provider_messaging.acknowledge_message(RacingDB(), owner, mid)
        assert refused.value.status_code == 409
        assert (await db.messages.find_one({"id": mid}))["read_by"] == []
    on_mongo(scenario)


# Review findings (27 Oct): the guardian-only minor taken off the row at send
# time, role and barn-wide notices, provider messages, horse care contacts,
# concurrent retries and replays.

KID = {"to_user_id": "kid-1", "participant_user_ids": ["kid-1", "mom-1"], "guardian_user_ids": ["mom-1"]}


def test_an_under_13_message_keeps_its_guardian_only_shape_and_corrects(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **KID)
        row = await db.messages.find_one({"id": mid})
        assert row["to_user_id"] == "mom-1" and "kid-1" not in row["participant_user_ids"]
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 200, r.text
        after = await db.messages.find_one({"id": mid})
        assert (after["to_user_id"], after["participant_user_ids"]) == (row["to_user_id"], row["participant_user_ids"])
    on_mongo(scenario)


def test_an_under_13_message_whose_guardian_link_was_revoked_is_not_corrected(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **KID)
        await db.guardian_links.update_one({"id": "gl-2"}, {"$set": {"status": "revoked"}})
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 403, r.text
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


def test_an_under_13_message_whose_guardian_is_now_withheld_is_not_corrected(on_mongo, monkeypatch):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **KID)

        async def withheld(db_, student_id):
            return {"mom-1"} if student_id == "sp-kid" else set()
        monkeypatch.setattr("core.safeguarding.guardian_notice_exceptions", withheld)
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "RECIPIENTS_CHANGED", r.text
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


@pytest.mark.parametrize("shape", [
    {"to_role": "rider"}, {"to_user_id": None, "participant_user_ids": []},
    {"provider_message": True}, {"provider_user_id": "vet-1"},
], ids=["role_notice", "barn_notice", "provider_message", "provider_user"])
def test_notices_and_provider_messages_cannot_be_corrected(on_mongo, shape):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        await db.messages.update_one({"id": mid}, {"$set": shape})
        assert (await correct(as_("trainer-1"), mid)).status_code == 409
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


def test_a_horse_care_message_is_corrected_only_while_its_recipients_are_still_care_contacts(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        await db.messages.update_one({"id": mid}, {"$set": {"horse_id": "h-1"}})
        ok = await correct(as_("trainer-1"), mid)
        assert ok.status_code == 200, ok.text
        await db.horses.update_one({"id": "h-1"}, {"$set": {"owner_id": "owner-2"}})
        r = await correct(as_("trainer-1"), mid, body="Lesson moves to noon.", expected=2, request_id="cor-000002")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "CARE_CONTACTS_CHANGED", r.text
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 11am."
    on_mongo(scenario)


def test_a_concurrent_retry_of_the_same_request_returns_the_saved_correction(on_mongo, monkeypatch):
    async def scenario(db, as_, seed, audits):
        from core import message_corrections
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")
        payload = {"body": "Lesson moves to 11am.", "reason": None, "expected_version": 1, "request_id": "cor-000001"}
        real = message_corrections._recheck_recipients
        inner, started = [], []

        async def interleave(db_, user_, actor, row, candidate, request):
            await real(db_, user_, actor, row, candidate, request)
            if not started:
                started.append(True)
                inner.append(await message_corrections.correct(db_, user_, mid, dict(payload)))
        monkeypatch.setattr(message_corrections, "_recheck_recipients", interleave)
        outer = await message_corrections.correct(db, author, mid, dict(payload))
        assert outer["body"] == inner[0]["body"] == "Lesson moves to 11am."
        row = await db.messages.find_one({"id": mid})
        assert len(row["correction_versions"]) == 2 and len(row["correction_requests"]) == 1
    on_mongo(scenario)


def test_a_replay_is_refused_once_the_message_is_protected_or_the_reason_differs(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        assert (await correct(as_("trainer-1"), mid, reason="Wrong time")).status_code == 200
        assert (await correct(as_("trainer-1"), mid, reason="Other")).status_code == 409
        assert (await correct(as_("trainer-1"), mid, reason="Wrong time")).status_code == 200
        await db.messages.update_one({"id": mid}, {"$set": {"deleted_at": "2026-10-27T12:00:00+00:00"}})
        assert (await correct(as_("trainer-1"), mid, reason="Wrong time")).status_code == 409
    on_mongo(scenario)


def test_a_correction_marks_the_message_unread_again(on_mongo):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        assert (await as_("owner-1").post(f"/api/messages/{mid}/read")).json()["read"] is True
        assert (await correct(as_("trainer-1"), mid)).json()["read"] is False
    on_mongo(scenario)


@pytest.mark.parametrize("addressed,student", [(TEEN, "sp-teen"), (KID, "sp-kid")], ids=["teen", "under_13"])
def test_a_second_guardian_revoked_after_sending_does_not_receive_the_correction(on_mongo, addressed, student):
    async def scenario(db, as_, seed, audits):
        await db.guardian_links.insert_one({
            "id": "gl-3", "barn_id": BARN, "student_profile_id": student, "guardian_user_id": "dad-1",
            "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1})
        mid = await compose(db, seed, "trainer-1", **addressed)
        assert "dad-1" in (await db.messages.find_one({"id": mid}))["guardian_user_ids"]
        await db.guardian_links.update_one({"id": "gl-3"}, {"$set": {"status": "revoked"}})
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "RECIPIENTS_CHANGED", r.text
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 10am."
    on_mongo(scenario)


def test_a_second_guardians_ended_account_blocks_the_correction(on_mongo):
    async def scenario(db, as_, seed, audits):
        await db.guardian_links.insert_one({
            "id": "gl-3", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "dad-1",
            "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1})
        mid = await compose(db, seed, "trainer-1", **ABOUT_TEEN)
        await db.users.update_one({"id": "dad-1"}, {"$set": {"account_status": "deleted"}})
        r = await correct(as_("trainer-1"), mid)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "RECIPIENTS_CHANGED", r.text
    on_mongo(scenario)


def test_the_inbox_judges_correction_on_the_stored_recipients(on_mongo):
    async def scenario(db, as_, seed, audits):
        # Only barn management posts a message with no person addressed (2 Nov 2026).
        mid = await compose(db, seed, "mgr", participant_user_ids=["owner-1", "owner-2"], to_user_id=None)
        row = await db.messages.find_one({"id": mid})
        assert not row.get("to_user_id") and "owner-1" in row["participant_user_ids"]
        listed = {m["id"]: m for m in (await as_("mgr").get("/api/messages")).json()}
        assert listed[mid]["can_correct"] is True and "participant_user_ids" not in listed[mid]
        assert (await correct(as_("mgr"), mid)).status_code == 200
    on_mongo(scenario)



def test_a_message_about_a_student_to_their_guardians_drops_an_ended_guardian(on_mongo):
    # The student is named but not a recipient, so their guardians come from the
    # student's own links rather than from a resolved minor recipient.
    async def scenario(db, as_, seed, audits):
        await db.guardian_links.insert_one({
            "id": "gl-3", "barn_id": BARN, "student_profile_id": "sp-kid", "guardian_user_id": "dad-1",
            "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1})
        mid = await compose(db, seed, "trainer-1", to_user_id="mom-1", participant_user_ids=["mom-1", "dad-1"],
                            guardian_user_ids=["mom-1", "dad-1"], student_profile_id="sp-kid")
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        await db.users.update_one({"id": "dad-1"}, {"$set": {"account_status": "deleted"}})
        r = await correct(as_("trainer-1"), mid, body="Lesson moves to noon.", expected=2, request_id="cor-000002")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "RECIPIENTS_CHANGED", r.text
        assert (await db.messages.find_one({"id": mid}))["body"] == "Lesson moves to 11am."
    on_mongo(scenario)


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
