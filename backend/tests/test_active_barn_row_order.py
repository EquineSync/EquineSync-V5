"""Lead's follow-ups to #1465 (14 Nov 2026): the oldest row decides, in MongoDB's own _id order, and a refusal comes
from that rule, not from a failed read. Real MongoDB (the in-memory fakes sort ids as text)."""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import active_barn as ab
from core import provider_messaging as pm

HOME, B, C = "barn_home", "barn_b", "barn_c"


def _row(_id, barn, role, **extra):
    row = {"_id": _id, "id": f"am-{_id}", "user_id": "mia", "barn_id": barn, "account_id": barn, "source": "invite",
           "account_type": "facility", "membership_status": "active", "role_status": "active", **extra}
    if role is not ...:
        row["role"] = role
    return row


def _manager():
    return {"id": "mia", "role": "barn_manager", "barn_id": HOME, "workspace": "barn"}


def run(rows):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=10000)
        db = client["es_row_order_" + uuid.uuid4().hex[:10]]
        try:
            await db.users.insert_one({"id": "mia", "role": "barn_manager", "barn_id": HOME, "account_status": "active",
                                       "role_status": "active"})
            if rows:
                await db.account_memberships.insert_many([dict(r) for r in rows])
            barns = {b["barn_id"]: b["role"] for b in await ab.barns_for(db, _manager())}
            try:
                user = _manager()
                await ab.apply_active_barn(db, user, B)
                switched = (user["barn_id"], user["role"])
            except HTTPException as exc:
                switched = exc.status_code
            reach = await pm.members_of_barn(db, ["mia"], B)
            return barns, switched, reach
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


@pytest.mark.usefixtures("_require_mongo")
class TestOldestRowDecides:
    def test_integer_ids_follow_mongodbs_order_not_their_text(self):
        """_id 9 is older than _id 10. As text "10" sorts first, which would let the later groom row decide."""
        barns, switched, reach = run([_row(10, B, "groom"), _row(9, B, None)])
        assert B not in barns and switched == 403 and reach == set()

    def test_the_oldest_row_with_a_role_decides_over_a_later_one_without(self):
        barns, switched, reach = run([_row(1, B, "rider"), _row(2, B, None)])
        assert barns[B] == "rider" and switched == (B, "rider") and reach == {"mia"}

    def test_a_refusal_is_the_rule_not_a_failed_read(self):
        """The same read that refuses barn B offers barn C, so the refusal is the role-less row, not an empty answer."""
        barns, switched, reach = run([_row(1, B, None), _row(2, C, "groom")])
        assert barns == {HOME: "barn_manager", C: "groom"} and switched == 403 and reach == set()

    def test_the_cap_applies_after_the_sort_so_it_never_drops_a_barns_oldest_row(self):
        """101 rows: the later groom row for B is stored first, the role-less oldest row last. Capped before sorting,
        the read would keep the groom row and drop the oldest one."""
        fillers = [_row(10 + i, f"barn_fill_{i}", "groom") for i in range(99)]
        barns, switched, _reach = run([_row(500, B, "groom"), *fillers, _row(0, B, None)])
        assert B not in barns and switched == 403

    def test_a_padded_role_is_the_role_held_there(self):
        barns, switched, reach = run([_row(1, B, "  rider  ")])
        assert barns[B] == "rider" and switched == (B, "rider") and reach == {"mia"}
