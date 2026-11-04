"""A task event that names no barn or tenant tells nobody (3 Nov 2026): the default audience query had no barn
filter in that case, so it reached admins and horse owners of every barn. The miss is logged with a count."""
import asyncio
import logging
import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

import notifications

pytestmark = pytest.mark.usefixtures("_require_mongo")


def _run(event):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = client["es_no_barn_" + uuid.uuid4().hex[:10]]
        try:
            await db.users.insert_many([
                {"id": "admin_a", "barn_id": "barn_a", "role": "admin"},
                {"id": "mgr_b", "barn_id": "barn_b", "role": "barn_manager"},
                {"id": "owner_a", "barn_id": "barn_a", "role": "horse_owner"},
            ])
            await db.horses.insert_one({"id": "h1", "barn_id": "barn_a", "owner_id": "owner_a"})
            return sorted(await notifications._candidate_recipients(db, event))
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


@pytest.mark.parametrize("missing", [{}, {"barn_id": None, "tenant_id": ""}, {"barn_id": None, "tenant_id": "default"}],
                         ids=["absent", "blank", "default_tenant"])
def test_no_barn_or_tenant_tells_nobody_and_is_counted(missing, caplog):
    before = notifications._no_barn_events
    with caplog.at_level(logging.WARNING, logger="notifications"):
        told = _run({"id": "ev1", "event_type": "task.created", "category": "vet", "subject_horse_ids": ["h1"], **missing})
    assert told == []
    assert notifications._no_barn_events == before + 1
    assert any("ev1" in r.getMessage() and "nobody was told" in r.getMessage() for r in caplog.records)


def test_a_barn_event_still_reaches_only_that_barn():
    event = {"id": "ev2", "event_type": "task.created", "category": "vet", "subject_horse_ids": ["h1"], "barn_id": "barn_a"}
    assert _run(event) == ["admin_a", "owner_a"]


def test_a_tenant_id_still_stands_in_for_the_barn():
    assert _run({"id": "ev3", "event_type": "task.created", "tenant_id": "barn_b"}) == ["mgr_b"]
