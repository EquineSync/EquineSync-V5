"""FF-29-R006 PR 0: a STOP that lands while a preferences save is in flight stays in force.

`PUT /notifications/preferences` (the owner portal's digest switch, `OwnerDigestCard.jsx`) used to read the stored
preferences, then write every field back, the SMS consent included, from that read. A STOP (or an opt-out on the
contact-preferences screen) that landed between the read and the write was undone: the number was opted back in
without the member asking. The save now writes only the fields it was sent; the defaults fill a row only when the
save creates it. Real Mongo, a private database per test, a fictional phone number, and no SMS is sent.
"""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

import notifications as N

PHONE = "+15555550123"   # fictional (555-01xx)
USER = {"id": "u1", "barn_id": "b1", "role": "owner"}


class _Preferences:
    """The real collection, with a hook that runs once, just before the preferences save writes."""

    def __init__(self, real):
        self._real, self.before_save = real, None

    async def _hook(self):
        hook, self.before_save = self.before_save, None
        if hook is not None:
            await hook()

    async def update_one(self, *args, **kwargs):
        await self._hook()
        return await self._real.update_one(*args, **kwargs)

    async def find_one_and_update(self, *args, **kwargs):
        await self._hook()
        return await self._real.find_one_and_update(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


class _Db:
    def __init__(self, real):
        self._real, self.notification_preferences = real, _Preferences(real.notification_preferences)

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __getitem__(self, name):
        return self.notification_preferences if name == "notification_preferences" else self._real[name]


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        real = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_stop_{uuid.uuid4().hex[:8]}"]
        db = _Db(real)

        async def current_user():
            return dict(USER)

        app = FastAPI()
        app.include_router(N.build_router(db, current_user), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                await callback(db, real, api)
        finally:
            await client.drop_database(real.name)
            client.close()
    asyncio.run(run())


async def _opted_in(real):
    await real.notification_preferences.insert_one({
        "user_id": USER["id"], "inbox_enabled": True, "email_enabled": True, "push_enabled": False,
        "digest_enabled": True, "inbox_rules": None, "email_rules": None,
        "sms_enabled": True, "sms_phone_number": PHONE, "sms_phone_hash": N._hash_value(PHONE),
        "sms_consent_status": "opted_in", "sms_consent_source": "contact_preferences",
        "sms_consent_language": N.SMS_CONSENT_LANGUAGE,
    })


@pytest.mark.parametrize("opt_out", ["stop_keyword", "contact_preferences"])
def test_an_opt_out_that_lands_while_a_preferences_save_is_in_flight_stays_in_force(monkeypatch, opt_out):
    monkeypatch.delenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", raising=False)

    async def check(db, real, api):
        await _opted_in(real)

        async def member_opts_out():
            if opt_out == "stop_keyword":
                r = await api.post("/api/notifications/sms/inbound",
                                   data={"From": PHONE, "Body": "STOP", "MessageSid": "SM-test"})
            else:
                r = await api.put("/api/notifications/sms-consent", json={"sms_enabled": False})
            assert r.status_code == 200, r.text
            stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
            assert stored["sms_consent_status"] == "opted_out" and stored["sms_enabled"] is False

        db.notification_preferences.before_save = member_opts_out
        r = await api.put("/api/notifications/preferences", json={"digest_enabled": False})
        assert r.status_code == 200, r.text
        assert db.notification_preferences.before_save is None, "the opt-out never ran inside the save"

        stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
        assert stored["digest_enabled"] is False                       # the save's own change landed
        assert stored["sms_enabled"] is False                          # and the opt-out was not undone
        assert stored["sms_consent_status"] == "opted_out"
        # The answer reports what is stored, not the read taken before the opt-out.
        assert r.json()["sms_enabled"] is False and r.json()["sms_consent_status"] == "opted_out"
        assert r.json()["digest_enabled"] is False
    _scenario(check)


def test_a_start_that_lands_while_a_preferences_save_is_in_flight_stays_in_force(monkeypatch):
    monkeypatch.delenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", raising=False)

    async def check(db, real, api):
        await _opted_in(real)
        await real.notification_preferences.update_one(
            {"user_id": USER["id"]}, {"$set": {"sms_enabled": False, "sms_consent_status": "opted_out"}})

        async def member_replies_start():
            r = await api.post("/api/notifications/sms/inbound",
                               data={"From": PHONE, "Body": "START", "MessageSid": "SM-test"})
            assert r.status_code == 200, r.text

        db.notification_preferences.before_save = member_replies_start
        r = await api.put("/api/notifications/preferences", json={"digest_enabled": False})
        assert r.status_code == 200, r.text
        assert db.notification_preferences.before_save is None
        stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
        assert stored["digest_enabled"] is False
        assert stored["sms_enabled"] is True and stored["sms_consent_status"] == "opted_in"
    _scenario(check)


def test_a_preferences_save_leaves_settings_changed_meanwhile_on_another_screen(monkeypatch):
    saved_at = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(N, "_now", lambda: saved_at)
    elsewhere = {"inbox_enabled": False, "email_enabled": False, "push_enabled": True,
                 "inbox_rules": {"task.completed": ["vet"]}, "email_rules": {}}

    async def check(db, real, api):
        await _opted_in(real)
        await real.notification_preferences.update_one(
            {"user_id": USER["id"]}, {"$set": {"updated_at": "2026-01-01T00:00:00+00:00"}})

        async def changed_on_another_screen():
            await real.notification_preferences.update_one({"user_id": USER["id"]}, {"$set": elsewhere})

        db.notification_preferences.before_save = changed_on_another_screen
        r = await api.put("/api/notifications/preferences", json={"digest_enabled": False})
        assert r.status_code == 200, r.text
        assert db.notification_preferences.before_save is None
        stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
        assert stored["digest_enabled"] is False
        assert {key: stored[key] for key in elsewhere} == elsewhere
        assert stored["updated_at"] == N._iso(saved_at)
    _scenario(check)


def test_a_save_on_a_sparse_row_keeps_an_opt_in_that_lands_meanwhile_and_fills_nothing_else():
    """A row another screen created (here quiet hours) lacks the SMS fields; the save must not fill them."""
    async def check(db, real, api):
        await real.notification_preferences.insert_one({"user_id": USER["id"], "quiet_hours": {"source": "barn"}})

        async def member_opts_in():
            r = await api.put("/api/notifications/sms-consent", json={"sms_enabled": True, "phone_number": PHONE})
            assert r.status_code == 200, r.text

        db.notification_preferences.before_save = member_opts_in
        r = await api.put("/api/notifications/preferences", json={"digest_enabled": False})
        assert r.status_code == 200, r.text
        assert db.notification_preferences.before_save is None
        stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
        assert stored["digest_enabled"] is False and stored["quiet_hours"] == {"source": "barn"}
        assert stored["sms_enabled"] is True and stored["sms_consent_status"] == "opted_in"
        assert stored["sms_phone_hash"] == N._hash_value(PHONE)
        assert not {"inbox_enabled", "email_enabled", "push_enabled", "inbox_rules", "email_rules"} & set(stored)
        # The answer fills what the row lacks with the defaults, as GET does.
        assert r.json()["email_enabled"] is True and r.json()["sms_consent_status"] == "opted_in"
        assert r.json()["inbox_rules"] == {k: sorted(v) for k, v in N.DEFAULT_INBOX_RULES.items()}
    _scenario(check)


def test_a_save_stores_none_of_the_fields_it_does_not_know():
    async def check(db, real, api):
        await _opted_in(real)
        await real.notification_preferences.update_one(
            {"user_id": USER["id"]}, {"$set": {"quiet_hours": {"source": "barn"}}})
        r = await api.put("/api/notifications/preferences", json={
            "digest_enabled": False, "quiet_hours": {"source": "own", "start": "21:00"},
            "owner_update_email": "off"})
        assert r.status_code == 200, r.text
        stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
        assert stored["digest_enabled"] is False and stored["quiet_hours"] == {"source": "barn"}
        assert "owner_update_email" not in stored
    _scenario(check)


def test_the_merged_defaults_hold_rules_as_sorted_lists_of_their_own():
    """Sets reach JSON in an order that changes between processes; and no caller may share the module's."""
    async def check(db, real, api):
        first = await N._get_user_prefs(real, "nobody")
        assert first["inbox_rules"] == {k: sorted(v) for k, v in N.DEFAULT_INBOX_RULES.items()}
        assert first["email_rules"] == {k: sorted(v) for k, v in N.DEFAULT_EMAIL_RULES.items()}
        first["inbox_rules"]["task.completed"].append("changed")
        second = await N._get_user_prefs(real, "nobody")
        assert "changed" not in second["inbox_rules"]["task.completed"]
        assert "changed" not in N.DEFAULT_INBOX_RULES["task.completed"]
    _scenario(check)


def test_a_first_save_still_stores_a_complete_row_with_sms_off():
    async def check(db, real, api):
        r = await api.put("/api/notifications/preferences", json={"digest_enabled": False})
        assert r.status_code == 200, r.text
        stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
        assert stored["digest_enabled"] is False
        assert {k: stored[k] for k in ("inbox_enabled", "email_enabled", "push_enabled")} == {
            "inbox_enabled": True, "email_enabled": True, "push_enabled": False}
        assert stored["inbox_rules"] == {k: sorted(v) for k, v in N.DEFAULT_INBOX_RULES.items()}
        assert stored["email_rules"] == {k: sorted(v) for k, v in N.DEFAULT_EMAIL_RULES.items()}
        assert stored["sms_enabled"] is False and stored["sms_consent_status"] == "not_opted_in"
        assert stored["sms_phone_number"] is None and stored["sms_phone_hash"] is None
        assert stored["sms_consent_language"] == N.SMS_CONSENT_LANGUAGE
        assert r.json()["digest_enabled"] is False and r.json()["sms_consent_status"] == "not_opted_in"
    _scenario(check)


def test_a_preferences_save_still_refuses_sms_fields():
    async def check(db, real, api):
        await _opted_in(real)
        r = await api.put("/api/notifications/preferences", json={"digest_enabled": False, "sms_enabled": True})
        assert r.status_code == 400
        stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
        assert stored["digest_enabled"] is True and stored["sms_consent_status"] == "opted_in"
    _scenario(check)
