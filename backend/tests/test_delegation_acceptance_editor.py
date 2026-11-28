"""FF-04-R004 PR 1: the editor-command path the delegation card uses (``care_editor_access_delegation``).

With ``IDENTITY_FEATURES=delegation_acceptance`` on, its grant stores an offer, and its revoke withdraws one. With the
switch off, its grant is ``active`` at once, as today. On real MongoDB, through the editor-command harness the access
editor tests use."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from test_care_editor_recovery import run_db, quiet_audit  # noqa: F401  (autouse fixture)
from test_input_recovery import config, encrypted  # noqa: F401  (autouse fixture)
from test_access_editor_recovery import access_seed, access_app
from test_access_stale_editor_restrictions import _command, _version

SWITCH = "delegation_acceptance"
MANAGER = {"id": "manager", "barn_id": "barn", "role": "barn_manager"}


def _switch(monkeypatch, on: bool) -> None:
    tokens = [t.strip() for t in os.environ.get("IDENTITY_FEATURES", "").split(",") if t.strip() and t.strip() != SWITCH]
    if on:
        tokens.append(SWITCH)
    if tokens:
        monkeypatch.setenv("IDENTITY_FEATURES", ",".join(tokens))
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)


async def _grant(client, request_id):
    end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    version = await _version(client, "", "access_delegation", "barn")
    return await _command(client, "", "access_delegation", "grant", "barn", version,
                          {"to_user_id": "trainer", "capabilities": ["training:write"], "ends_at": end,
                           "reason": "Synthetic coverage"}, request_id)


@pytest.mark.requires_mongo
def test_with_the_switch_on_the_editor_grant_stores_an_offer_and_the_editor_revoke_withdraws_it(_require_mongo,
                                                                                             monkeypatch):
    _switch(monkeypatch, True)

    async def check(db):
        await access_seed(db)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await _grant(client, "r004-grant")
            assert r.status_code in (200, 201), r.text
            row = await db.delegations.find_one({"to_user_id": "trainer"}, {"_id": 0})
            assert row["status"] == "pending", row
            version = await _version(client, "", "access_delegation", "barn")
            r = await _command(client, "", "access_delegation", "revoke", "barn", version,
                               {"delegation_id": row["id"], "reason": "Not needed"}, "r004-revoke")
            assert r.status_code in (200, 201), r.text
            assert (await db.delegations.find_one({"id": row["id"]}, {"_id": 0}))["status"] == "revoked"

    run_db(check)


@pytest.mark.requires_mongo
def test_with_the_switch_off_the_editor_grant_is_active_at_once(_require_mongo, monkeypatch):
    _switch(monkeypatch, False)

    async def check(db):
        await access_seed(db)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await _grant(client, "r004-grant-off")
            assert r.status_code in (200, 201), r.text
            row = await db.delegations.find_one({"to_user_id": "trainer"}, {"_id": 0})
            assert row["status"] == "active" and "offered_at" not in row, row

    run_db(check)
