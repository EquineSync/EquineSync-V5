"""FF-35-R002: an unreadable invite never grants the self-signup trial (31 Oct 2026).

FD-2026-09-28-38 / FD-2026-10-07-51: 14 days on a first subscription, none
for an invited provider, none for a barn with a prior subscription. The
invite lookup used to treat a database error as "not invited", which gave an
invited provider the 14 days. Real Mongo, private database per test; no
Stripe calls.
"""
import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

from core import billing_workspace
from routes import subscriptions as S
from routes.auth import welcome_trial_line


class _Unreadable:
    async def find_one(self, *a, **k):
        raise ConnectionError("server selection timed out")


class _DB:
    def __init__(self): self.account_memberships = _Unreadable()


def test_an_unreadable_invite_lookup_raises_instead_of_answering_not_invited():
    with pytest.raises(S.TrialEligibilityUnavailable):
        asyncio.run(S.provider_was_invited(_DB(), {"id": "u1", "role": "veterinarian"}))
    # The marks on the user row still answer without a lookup.
    assert asyncio.run(S.provider_was_invited(_DB(), {"id": "u2", "via_invite_id": "inv-1"})) is True


class _InviteLookupFails:
    """The real database, except the invite read behind the Provider trial."""
    def __init__(self, db): self._db = db

    def __getattr__(self, name):
        coll = getattr(self._db, name)
        if name != "account_memberships":
            return coll

        class _Coll:
            def __getattr__(self, attr): return getattr(coll, attr)

            async def find_one(self, query, *a, **k):
                if "invited_by_id" in query:
                    raise ConnectionError("server selection timed out")
                return await coll.find_one(query, *a, **k)
        return _Coll()

    def __getitem__(self, name): return getattr(self, name)


def test_checkout_refuses_with_503_and_touches_no_stripe_when_the_invite_is_unreadable(_require_mongo, monkeypatch):
    def no_stripe(*a, **k):
        raise AssertionError("no Stripe call may happen before the trial is decided")
    monkeypatch.setattr(S, "stripe_client", no_stripe)
    monkeypatch.setattr(S, "_ensure_stripe_customer", no_stripe)
    monkeypatch.setattr(S, "_require_stripe_session_guard", lambda kind: False)
    monkeypatch.setattr(S, "_validate_origin_or_400", lambda origin: origin)

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        real = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_trial_{uuid.uuid4().hex[:8]}"]
        provider = {"id": "u_vet", "role": "veterinarian", "minor_status": "adult"}
        provider["barn_id"] = billing_workspace.personal_workspace_id(provider)
        await real.users.insert_one(dict(provider))
        await real.plans.insert_one({"tier_code": "service_provider_premium", "active": True,
                                     "monthly_price_cents": 1500, "stripe_price_id_monthly": "price_test_provider"})

        async def current():
            return dict(provider)
        app = FastAPI()
        app.include_router(S.build_router(db=_InviteLookupFails(real), get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                r = await c.post("/api/subscriptions/checkout", json={
                    "plan_tier_code": "service_provider_premium", "billing_cycle": "monthly",
                    "origin_url": "http://localhost:3000"})
            assert r.status_code == 503, r.text
            assert "Nothing was charged" in r.json()["detail"]
            assert await real.subscriptions.count_documents({}) == 0
        finally:
            await client.drop_database(real.name)
            client.close()
    asyncio.run(run())


def test_the_welcome_email_names_the_trial_the_plan_actually_has():
    self_signup = {"id": "u1", "role": "service_provider"}
    invited = {"id": "u2", "role": "farrier", "via_invite_id": "inv-1"}
    legacy = welcome_trial_line(self_signup, "owner_rider", "Owner Rider", local_trial=True, modern=False)
    assert legacy.startswith("Your 7-day free trial of the Owner Rider tier starts now.")
    modern = welcome_trial_line(self_signup, "trainer_lesson_15", "Trainer Lesson 15", local_trial=False, modern=True)
    assert modern == f"Your {S.TRIAL_DAYS}-day free trial of the Trainer Lesson 15 plan starts when you finish checkout."
    assert "7-day" not in modern
    # An invited provider's Provider plan carries no trial (FD-2026-09-28-38).
    assert welcome_trial_line(invited, "service_provider_premium", "Provider", local_trial=False, modern=True) == \
        "Finish checkout to start the Provider plan."
    assert welcome_trial_line(self_signup, "free", "Free", local_trial=False, modern=False) == ""
