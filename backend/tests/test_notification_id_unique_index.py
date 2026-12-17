"""notifications.id is unique (FF-30-R009 follow-up; the lead's answer on #1701, 7736942171).

A notice written once by a fixed id (an upsert on {"id": ...}) is one row even when two requests write it at the same
moment, because MongoDB retries the losing upsert as an update once the id is under a unique index. Rows that already
share an id fail the index build at startup, reported as the "notification_ids" block, and stop nothing else.
"""
import asyncio
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError

from core.mongo import mongo_client_kwargs


def _on_db(mongo_url, scenario):
    async def run():
        client = AsyncIOMotorClient(mongo_url, **mongo_client_kwargs(mongo_url))
        db = client[f"nidx_{uuid.uuid4().hex[:12]}"]
        try:
            await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


@pytest.fixture
def blocks(monkeypatch):
    """The startup blocks as this test leaves them, put back afterwards."""
    from core import runtime_state
    saved = dict(runtime_state._index_blocks)
    yield runtime_state
    runtime_state._index_blocks.clear()
    runtime_state._index_blocks.update(saved)


def test_notification_ids_are_unique_under_one_named_index(mongo_url, _require_mongo):
    import notifications

    async def scenario(db):
        await notifications.ensure_notification_id_index(db)
        indexes = await db.notifications.index_information()
        assert notifications.NOTIFICATION_ID_INDEX in indexes, sorted(indexes)
        index = indexes[notifications.NOTIFICATION_ID_INDEX]
        assert index["key"] == [("id", 1)] and index.get("unique") is True, index
        await db.notifications.insert_one({"id": "ntf_once", "user_id": "u1"})
        with pytest.raises(DuplicateKeyError):
            await db.notifications.insert_one({"id": "ntf_once", "user_id": "u1"})
    _on_db(mongo_url, scenario)


def test_rows_already_sharing_an_id_fail_their_own_block_and_nothing_else(mongo_url, _require_mongo, blocks):
    # The lead: a duplicate found at startup is reported as a failed index block (as /api/health/ready lists
    # index_blocks_failed), and the app keeps starting.
    import notifications
    from core import lifespan

    async def scenario(db):
        await db.notifications.insert_many([{"id": "ntf_twice", "user_id": "u1"}, {"id": "ntf_twice", "user_id": "u2"}])
        try:
            await lifespan.ensure_notification_ids(db)
        except DuplicateKeyError:
            pytest.fail("startup stopped on rows that share an id")
        assert "notification_ids" in blocks.failed_index_blocks()
        assert notifications.NOTIFICATION_ID_INDEX not in await db.notifications.index_information()
        # The collection's other indexes are built apart from it, in the task-engine block, so they still build.
        await notifications.ensure_indexes(db)
        assert {"user_id_1_created_at_-1", "user_id_1_read_at_1"} <= set(await db.notifications.index_information())
        await db.notifications.delete_one({"user_id": "u2"})
        await lifespan.ensure_notification_ids(db)
        assert blocks._index_blocks["notification_ids"] is True   # built, so reported ensured
        assert notifications.NOTIFICATION_ID_INDEX in await db.notifications.index_information()
    _on_db(mongo_url, scenario)


def test_startup_builds_it_as_a_block_of_its_own():
    # Outside the task-engine block, whose failure would skip every index after it.
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "core" / "lifespan.py").read_text()
    assert "await ensure_notification_ids(db)" in source, "startup never builds the notifications.id index"
    after_task_engine = source.index('runtime_state.mark_index_block("task_engine", False)')
    call = source.index("await ensure_notification_ids(db)")
    assert call > after_task_engine
    assert source[after_task_engine:call].count("\n        try:") == 0


ROUNDS, AT_ONCE = 20, 30   # without the index, 4 to 8 of 20 such rounds left two rows (three trials)


@pytest.mark.parametrize("path", ["acknowledgement", "amendment"])
def test_one_notice_written_at_once_by_many_requests_is_one_row(mongo_url, _require_mongo, path):
    # The two fixed-id notices the lead named: the acknowledgement's (acknowledgement_receipts._tell) and an amendment's
    # (agreement_amendments._notice_id, written by tell_signer).
    import notifications
    from core import acknowledgement_receipts as receipts
    from core import agreement_amendments as amendments
    from core import in_app_notices

    async def write(db, request):
        if path == "acknowledgement":
            await receipts._tell(db, request=request, user_id="owner", now="2026-12-15T12:00:00+00:00")
        else:
            notice_id = amendments._notice_id(request, 2)
            await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
                "id": notice_id, "user_id": "owner", "event_id": request["id"], "category": "documents",
                "title": "A change to sign", "summary": "", "link": "/owner-documents", "barn_id": request["barn_id"],
                "occurred_at": "2026-12-15T12:00:00+00:00", "read_at": None,
                "created_at": "2026-12-15T12:00:00+00:00"}}, upsert=True)

    async def scenario(db):
        await notifications.ensure_notification_id_index(db)
        for n in range(ROUNDS):
            request = {"id": f"req-{n}", "barn_id": "barn-1", "display_name": "Boarding agreement",
                       "subject_user_id": "owner"}
            await asyncio.gather(*(write(db, request) for _ in range(AT_ONCE)))
            assert await db.notifications.count_documents({"event_id": request["id"]}) == 1
    _on_db(mongo_url, scenario)


def test_a_billing_notice_written_twice_is_answered_without_an_error(mongo_url, _require_mongo, monkeypatch):
    # The lead: a duplicate insert answers as its callers expect, never a 500. A trainer invoice's notice has a fixed
    # id ("notice_" + the invoice's id); a second write of it is told as "unknown", and the request goes on.
    import notifications
    from routes import billing

    async def no_recipients(*args, **kwargs):
        raise RuntimeError("no mail in this test")
    monkeypatch.setattr(billing, "resolve_delivery_recipients", no_recipients)

    async def scenario(db):
        await notifications.ensure_notification_id_index(db)
        answers = []
        for _ in range(2):
            answers.append(await billing.notify_owner_billing(
                db, owner_id="owner", title="Invoice", summary="Due soon", event_type="trainer_invoice.issued",
                event_id="inv-1", horse_id=None, actor={"id": "trainer", "barn_id": "barn-1"},
                new_id=lambda: "notice_inv-1", source_kind="trainer_invoice", barn_name="Barn"))
        assert [a["in_app"]["status"] for a in answers] == ["created", "unknown"]
        assert await db.notifications.count_documents({"id": "notice_inv-1"}) == 1
    _on_db(mongo_url, scenario)
