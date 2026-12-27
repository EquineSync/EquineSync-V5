"""A trainer's pending share cannot publish a session the manager has since changed."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection

from tests.test_training_ledger_publication import WORK, events, share
from tests.test_training_programs import BARN, db, h, ok, on  # noqa: F401 (shared fixtures)


@pytest.mark.parametrize("manager_shares", [False, True], ids=["still-private", "already-shared"])
def test_share_refuses_a_second_horse_substitution_on_the_same_training_session(client, db, monkeypatch, manager_shares):
    db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Clover"})
    created = ok(client.post("/api/training", headers=h("trainer_tp"), json={"horse_id": "h1", **WORK}))
    session_id = created["id"]

    def substitute(horse, reason):
        return ok(client.post(f"/api/training/{session_id}/substitute", headers=h("manager_tp"),
                              json={"substitute_horse_id": horse, "reason": reason}))

    first = substitute("h2", "First replacement")
    prior = events(db, session_id)
    assert first["substitution_state"] == "substituted" and first["substitute_horse_id"] == "h2"
    assert [event["event_type"] for event in prior] == ["training.substituted"]

    manager_ready, trainer_ready, manager_done = Event(), Event(), Event()
    update = AsyncIOMotorCollection.update_one

    async def order_writes(collection, query, changes, *args, **kwargs):
        if collection.full_name == db.training.full_name and query.get("id") == session_id:
            fields = changes.get("$set", {})
            if fields.get("substitute_horse_id") == "h3":
                manager_ready.set()  # The manager has finished transaction and fence setup.
                if not await asyncio.to_thread(trainer_ready.wait, 30):
                    raise TimeoutError("Trainer did not reach the share write")
            elif fields.get("owner_shared_by_user_id") == "trainer_tp" and not trainer_ready.is_set():
                trainer_ready.set()  # The trainer has read the first substitution in its snapshot.
                if not await asyncio.to_thread(manager_done.wait, 30):
                    raise TimeoutError("Manager did not finish the second substitution")
        return await update(collection, query, changes, *args, **kwargs)

    def replace_again():
        try:
            revised = substitute("h3", "Second replacement")
            if manager_shares:
                return ok(share(client, session_id, True, "manager_tp"))
            return revised
        finally:
            manager_done.set()

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", order_writes)
    with ThreadPoolExecutor(max_workers=1) as pool:
        manager = pool.submit(replace_again)
        try:
            assert manager_ready.wait(30)
            stale_share = share(client, session_id, True)
        finally:
            trainer_ready.set()
        second = manager.result(timeout=30)

    assert second["substitution_state"] == first["substitution_state"]
    assert second["trainer_id"] == first["trainer_id"] == "trainer_tp"
    assert second["horse_id"] == first["horse_id"] == "h1"
    assert second["substitute_horse_id"] == "h3" and second["substituted_by_user_id"] == "manager_tp"
    assert second["updated_at"] != first["updated_at"]
    assert stale_share.status_code == 409
    saved = db.training.find_one({"id": session_id}, {"_id": 0})
    assert saved.pop("created_by_user_id") == "trainer_tp"   # who logged it is stored, and no answer gives it
    assert saved == second
    history = events(db, session_id)
    if manager_shares:
        assert saved["owner_visible"] is True and saved["visibility"] == "owner_visible"
        assert saved["owner_shared_by_user_id"] == "manager_tp"
        assert len(history) == len(prior) + 2
        publication = history[-1]
        assert (publication["event_type"], publication["created_by_user_id"]) == ("training.shared_with_owner", "manager_tp")
        assert publication["metadata"]["owner_visible"] is True
        substitutions = history[:-1]
    else:
        assert saved["owner_visible"] is False and saved["visibility"] == "internal"
        substitutions = history
    assert substitutions[:-1] == prior
    assert (substitutions[-1]["event_type"], substitutions[-1]["created_by_user_id"]) == ("training.substituted", "manager_tp")
    assert substitutions[-1]["metadata"]["substitute_horse_id"] == "h3"
