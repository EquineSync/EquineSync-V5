"""FF-06-R008: a new medication, vet record or injury records who entered it, so authorship can be shown and protected.
New rows only; backfilling older rows is the founder's decision. A ledger share never carries it."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_ledger_grants as hlg
from test_c103_minor_owner_writes import BARN, _headers, _seed

ROWS = [
    ("/api/medications", "medications", {"name": "Bute", "dosage": "1 g", "frequency": "daily"}),
    ("/api/vet-records", "vet_records", {"type": "vaccination", "title": "Spring vaccines", "date": "2026-11-01"}),
    ("/api/injuries", "injuries", {"title": "Heel cut"}),
]


@pytest.mark.parametrize("url,collection,body", ROWS)
def test_a_new_clinical_row_records_who_entered_it(client, isolated_app_database, url, collection, body):
    db = isolated_app_database
    _seed(db, client)
    made = client.post(url, headers=_headers("manager", "barn_manager"), json={"horse_id": "h_adult", **body})
    assert made.status_code == 200, made.text
    row = db[collection].find_one({"id": made.json()["id"]})
    assert (row["created_by_user_id"], row["created_by_name"]) == ("manager", "manager")


def test_a_ledger_share_never_carries_who_entered_a_row(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    for url, _collection, body in ROWS:
        assert client.post(url, headers=_headers("manager", "barn_manager"), json={"horse_id": "h_adult", **body}).status_code == 200
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})

    async def view():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(mongo[db.name], horse, {"id": "g1", "category": "provider", "redactions": []})
        finally:
            mongo.close()
    shared = asyncio.run(view())
    rows = [*shared["health"]["medications"], *shared["health"]["vet_records"], *shared["health"]["injuries"]]
    assert len(rows) == 3
    assert not any("created_by_user_id" in row or "created_by_name" in row for row in rows)
    assert BARN
