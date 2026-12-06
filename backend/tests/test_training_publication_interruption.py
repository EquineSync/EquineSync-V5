"""A trainer can retry an interrupted publication without losing its action history."""

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import OperationFailure

from tests.test_training_ledger_publication import WORK, events, share
from tests.test_training_programs import db, h, ok, on  # noqa: F401 (shared fixtures)


@pytest.mark.parametrize("choice", [True, False], ids=["share", "withdraw"])
def test_interrupted_publication_and_ordinary_retry_commit_one_action(client, db, monkeypatch, choice):
    created = ok(client.post("/api/training", headers=h("trainer_tp"), json={"horse_id": "h1", **WORK}))
    session_id = created["id"]
    if not choice:
        ok(share(client, session_id, True, "manager_tp"))
    record = {"id": session_id}
    before = db.training.find_one(record)
    previous_events = events(db, session_id)
    assert before["owner_visible"] is (not choice)
    assert len(previous_events) == (0 if choice else 1)

    event_type = "training.shared_with_owner" if choice else "training.unshared_from_owner"
    target_collection = db.lesson_training_events.full_name
    original_insert = AsyncIOMotorCollection.insert_one
    interruptions = []

    async def interrupt_once(collection, document, *args, **kwargs):
        if (not interruptions and collection.full_name == target_collection
                and document.get("collection") == "training" and document.get("record_id") == session_id
                and document.get("event_type") == event_type):
            interruptions.append(document["event_type"])
            raise OperationFailure("Synthetic publication history insert interrupted")
        return await original_insert(collection, document, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCollection, "insert_one", interrupt_once)
        patch.setattr(client._transport, "raise_server_exceptions", False)
        interrupted = share(client, session_id, choice)
    assert interruptions == [event_type]
    assert 500 <= interrupted.status_code < 600
    after_failure = db.training.find_one(record)
    history_after_failure = events(db, session_id)

    # Take independent snapshots before issuing the same ordinary request, even on the red baseline.
    retry = ok(share(client, session_id, choice))
    after_retry = db.training.find_one(record)
    history_after_retry = events(db, session_id)
    repeat = ok(share(client, session_id, choice))

    # Report both halves of the regression in one native assertion, including the real retry result.
    rollback_and_retry = (after_failure == before, history_after_failure == previous_events,
                          len(history_after_retry) - len(previous_events))
    assert rollback_and_retry == (True, True, 1)
    assert retry["id"] == session_id and retry["owner_visible"] is choice
    assert after_retry["owner_visible"] is choice
    visibility = "owner_visible" if choice else "internal"
    assert after_retry["visibility"] == retry["visibility"] == visibility
    stamp = "owner_shared" if choice else "owner_unshared"
    assert after_retry[f"{stamp}_by_user_id"] == retry[f"{stamp}_by_user_id"] == "trainer_tp"
    assert after_retry[f"{stamp}_at"] == retry[f"{stamp}_at"] and retry[f"{stamp}_at"]
    assert history_after_retry[:-1] == previous_events
    action = history_after_retry[-1]
    assert action["event_type"] == event_type and action["created_by_user_id"] == "trainer_tp"
    assert action["metadata"]["owner_visible"] is choice
    assert repeat == retry
    assert db.training.find_one(record) == after_retry
    assert events(db, session_id) == history_after_retry
