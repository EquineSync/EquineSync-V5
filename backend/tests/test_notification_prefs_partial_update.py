"""A partial save of notification preferences by someone who never saved any
used to fail with a 500: the default rules hold categories as Python sets,
which Mongo cannot store. They are stored as sorted lists now, and dispatch
reads them the same way. Real Mongo, private database."""
import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
from fastapi import FastAPI

import notifications as N


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_prefs_{uuid.uuid4().hex[:8]}"]
        user = {"id": "u1", "barn_id": "b1", "role": "barn_manager"}
        app = FastAPI()
        app.include_router(N.build_router(db, lambda: user, include_sms_webhooks=False), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                await callback(db, api)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def test_a_first_partial_save_stores_the_default_rules_as_lists():
    async def check(db, api):
        r = await api.put("/api/notifications/preferences", json={"email_enabled": False})
        assert r.status_code == 200, r.text
        stored = await db.notification_preferences.find_one({"user_id": "u1"}, {"_id": 0})
        assert stored["email_enabled"] is False
        assert stored["inbox_rules"] == {k: sorted(v) for k, v in N.DEFAULT_INBOX_RULES.items()}
        assert stored["email_rules"] == {k: sorted(v) for k, v in N.DEFAULT_EMAIL_RULES.items()}
        assert r.json()["email_rules"] == stored["email_rules"]
        # A second partial save keeps what is stored and still succeeds.
        again = await api.put("/api/notifications/preferences", json={"inbox_enabled": False})
        assert again.status_code == 200, again.text
        stored = await db.notification_preferences.find_one({"user_id": "u1"}, {"_id": 0})
        assert stored["email_enabled"] is False and stored["inbox_enabled"] is False
    _scenario(check)


def test_stored_list_rules_match_exactly_as_the_default_sets_do():
    for defaults in (N.DEFAULT_EMAIL_RULES, N.DEFAULT_INBOX_RULES):
        listed = N._storable_rules(defaults)
        for event in [*defaults, "task.created"]:            # plus an event type with no rule
            for cat in ("medication", "farrier", "vet", None):
                assert N._rule_matches(listed, event, cat) == N._rule_matches(defaults, event, cat)
    assert N._rule_matches({"x": "*"}, "x", "vet") and N._storable_rules({"x": "*"}) == {"x": "*"}
    assert N._storable_rules({"task.skipped": ["*"]}) == {"task.skipped": ["*"]}
    assert N._storable_rules(None) is None


def test_rules_sent_by_the_client_are_stored_as_sent():
    async def check(db, api):
        body = {"email_rules": {"task.skipped": ["vet", "medication"]}, "inbox_rules": {"task.completed": ["*"]}}
        r = await api.put("/api/notifications/preferences", json=body)
        assert r.status_code == 200, r.text
        stored = await db.notification_preferences.find_one({"user_id": "u1"}, {"_id": 0})
        assert stored["email_rules"] == {"task.skipped": ["vet", "medication"]}
        assert stored["inbox_rules"] == {"task.completed": ["*"]}
    _scenario(check)
