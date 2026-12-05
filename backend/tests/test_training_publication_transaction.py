"""Publication history survives driver errors and a concurrent trainer/manager choice."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import OperationFailure

from tests.test_training_ledger_publication import events, historical, share
from tests.test_training_programs import db, ok, on  # noqa: F401 (shared fixtures)


def test_publication_aborts_an_already_inserted_history_entry(client, db, monkeypatch):
    historical(db, owner_visible=False, visibility="internal")
    before = db.training.find_one({"id": "older"})
    insert = AsyncIOMotorCollection.insert_one
    accepted = []

    async def interrupt_after_insert(collection, document, *args, **kwargs):
        result = await insert(collection, document, *args, **kwargs)
        if (collection.full_name == db.lesson_training_events.full_name
                and document.get("record_id") == "older" and document.get("event_type") == "training.shared_with_owner"):
            accepted.append(document["id"])
            raise OperationFailure("Synthetic interruption after the history insert")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCollection, "insert_one", interrupt_after_insert)
        patch.setattr(client._transport, "raise_server_exceptions", False)
        interrupted = share(client, "older", True)
    assert len(accepted) == 1
    assert interrupted.status_code == 503
    assert events(db, "older") == []
    assert db.training.find_one({"id": "older"}) == before
    assert ok(share(client, "older", True))["owner_visible"] is True
    assert len(events(db, "older")) == 1


def test_concurrent_same_choice_returns_the_committed_managers_action(client, db, monkeypatch):
    historical(db, owner_visible=False, visibility="internal")
    trainer_ready, manager_done = Event(), Event()
    update = AsyncIOMotorCollection.update_one

    async def pause_trainer(collection, query, changes, *args, **kwargs):
        if (collection.full_name == db.training.full_name and query.get("id") == "older"
                and changes.get("$set", {}).get("owner_shared_by_user_id") == "trainer_tp"
                and not trainer_ready.is_set()):
            trainer_ready.set()
            if not await asyncio.to_thread(manager_done.wait, 30):
                raise TimeoutError("Manager did not finish the competing share")
        return await update(collection, query, changes, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", pause_trainer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        trainer = pool.submit(share, client, "older", True)
        try:
            assert trainer_ready.wait(30)
            manager = ok(share(client, "older", True, "manager_tp"))
        finally:
            manager_done.set()
        replay = trainer.result(timeout=30)

    assert replay.status_code == 200
    assert replay.json() == manager
    assert manager["owner_shared_by_user_id"] == "manager_tp"
    history = events(db, "older")
    assert [(e["event_type"], e["created_by_user_id"]) for e in history] == [
        ("training.shared_with_owner", "manager_tp"),
    ]
