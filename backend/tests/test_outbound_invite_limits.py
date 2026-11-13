"""Reliability R1 (lead, 12-13 Nov 2026): invitation mail to typed addresses is capped (core/outbound_invites.py).

Real app and Mongo; no mail is sent (the key is blanked, so the mailer only logs). Rate limits are switched on for
these tests only (the suite runs with ``RATE_LIMIT_ENABLED`` off), and the caps are set small where a test needs to
reach one. Every mail to a typed address counts: a new invitation, a resend, and a guardian invitation.
"""
from __future__ import annotations

import pytest

from test_c103_minor_owner_writes import BARN, _headers, _seed

MANAGER = _headers("manager", "barn_manager")
KNOWN, UNKNOWN = "known-person@example.com", "nobody-here@example.com"


@pytest.fixture(autouse=True)
def _limits_on(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    for name in ("OUTBOUND_INVITE_ADDRESS_CAP", "OUTBOUND_INVITE_PERSON_CAP", "OUTBOUND_INVITE_BARN_CAP",
                 "OUTBOUND_INVITE_NEVER_PAID_CAP", "OUTBOUND_INVITE_WINDOW_HOURS", "OUTBOUND_INVITE_PROVIDER_CAP"):
        monkeypatch.delenv(name, raising=False)


def _world(db, client):
    _seed(db, client)
    db.users.insert_many([
        {"id": "known-acct", "email": KNOWN, "full_name": "Known Person", "role": "horse_owner", "barn_id": "barn_c103_b",
         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"},
        {"id": "manager2", "email": "manager2@example.com", "full_name": "Second Manager", "role": "barn_manager",
         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"},
    ])


def _invite(client, email, headers=MANAGER):
    return client.post("/api/invites", headers=headers, json={"email": email, "role": "horse_owner", "barn_id": BARN})


def _refused(response, scope):
    assert response.status_code == 429, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "invitation_mail_limit" and detail["scope"] == scope
    wait = int(response.headers["Retry-After"])
    assert wait == detail["retry_after_seconds"] and 0 < wait <= 24 * 3600
    assert ":" not in detail["message"]          # a wait, never a clock time; the screen formats that
    return detail


def test_one_address_gets_three_mails_a_day_from_a_barn_and_the_link_already_sent_survives(client, isolated_app_database):
    db = isolated_app_database
    _world(db, client)
    created = _invite(client, UNKNOWN)
    assert created.status_code in (200, 201), created.text
    invite_id = created.json()["id"]
    for _ in range(2):
        assert client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER).status_code in (200, 201)
    before = db.invites.find_one({"id": invite_id})
    _refused(client.post(f"/api/invites/{invite_id}/resend", headers=MANAGER), "address")
    after = db.invites.find_one({"id": invite_id})
    assert after["token_hash"] == before["token_hash"] and len(after["sends"]) == 3   # no new link, no new send
    # The list says when this address can be mailed again; another address is free now.
    rows = {r["email"]: r for r in client.get("/api/invites", headers=MANAGER).json()}
    assert rows[UNKNOWN]["mail_available_at"]
    other = _invite(client, KNOWN)
    assert other.status_code in (200, 201) and next(
        r for r in client.get("/api/invites", headers=MANAGER).json() if r["email"] == KNOWN)["mail_available_at"] is None


def test_revoking_and_inviting_again_is_counted_on_the_address(client, isolated_app_database):
    db = isolated_app_database
    _world(db, client)
    for _ in range(3):
        made = _invite(client, UNKNOWN)
        assert made.status_code in (200, 201), made.text
        assert client.post(f"/api/invites/{made.json()['id']}/revoke", headers=MANAGER).status_code == 200
    _refused(_invite(client, UNKNOWN), "address")
    assert db.invites.count_documents({"email": UNKNOWN}) == 3     # the refused one wrote nothing


def test_a_known_and_an_unknown_address_are_refused_alike(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")
    assert _invite(client, "first@example.com").status_code in (200, 201)
    known, unknown = _invite(client, KNOWN), _invite(client, UNKNOWN)
    a, b = _refused(known, "person"), _refused(unknown, "person")
    assert a["message"].startswith("You've sent 1 invitation email in the last 24 hours.")   # one, not "emails"
    assert {k: v for k, v in a.items() if k != "retry_after_seconds"} == {k: v for k, v in b.items() if k != "retry_after_seconds"}
    assert abs(a["retry_after_seconds"] - b["retry_after_seconds"]) <= 2
    assert db.invites.count_documents({"email": {"$in": [KNOWN, UNKNOWN]}}) == 0


def test_the_barn_budget_is_shared_by_its_people(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("OUTBOUND_INVITE_BARN_CAP", "2")
    assert _invite(client, "a@example.com").status_code in (200, 201)
    second = _headers("manager2", "barn_manager")
    assert _invite(client, "b@example.com", headers=second).status_code in (200, 201)
    _refused(_invite(client, "c@example.com", headers=second), "barn")
    _refused(_invite(client, "d@example.com"), "barn")


def test_a_guardian_invitation_counts_and_a_reused_one_does_not(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "2")

    def guardian(email):
        return client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                           json={"email": email, "relationship": "parent"})

    assert guardian("parent-one@example.com").status_code in (200, 201)
    assert guardian("parent-one@example.com").status_code in (200, 201)   # reused: no mail, nothing counted
    assert _invite(client, "x@example.com").status_code in (200, 201)
    _refused(guardian("parent-two@example.com"), "person")
    assert db.invites.count_documents({"email": "parent-two@example.com"}) == 0


def test_limits_are_off_where_every_rate_limit_is_off(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")
    made = _invite(client, UNKNOWN)
    for _ in range(3):
        assert client.post(f"/api/invites/{made.json()['id']}/resend", headers=MANAGER).status_code in (200, 201)
    assert db.outbound_invite_limits.count_documents({}) == 0


def test_a_barn_that_has_never_paid_can_be_given_a_lower_number(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("OUTBOUND_INVITE_NEVER_PAID_CAP", "1")
    assert _invite(client, "a@example.com").status_code in (200, 201)
    _refused(_invite(client, "b@example.com"), "person")
    # A plan in force lifts it back to the usual number.
    db.subscriptions.insert_one({"id": "sub_c103", "barn_id": BARN, "status": "active", "plan_tier_code": "starter_barn"})
    db.barns.update_one({"id": BARN}, {"$set": {"subscription_id": "sub_c103"}})
    assert _invite(client, "b@example.com").status_code in (200, 201)


# ---------------------------------------------------------------- the module itself

def test_settings_fall_back_on_anything_unreadable(monkeypatch):
    from core import outbound_invites as oi
    for raw in ("", "0", "-3", "lots"):
        monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", raw)
        assert oi._setting("OUTBOUND_INVITE_ADDRESS_CAP") == 3
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "7")
    assert oi._setting("OUTBOUND_INVITE_ADDRESS_CAP") == 7
    assert oi.DEFAULTS == {"OUTBOUND_INVITE_WINDOW_HOURS": 24, "OUTBOUND_INVITE_ADDRESS_CAP": 3,
                           "OUTBOUND_INVITE_PERSON_CAP": 50, "OUTBOUND_INVITE_BARN_CAP": 50,
                           "OUTBOUND_INVITE_NEVER_PAID_CAP": 50, "OUTBOUND_INVITE_PROVIDER_CAP": 20}


@pytest.mark.requires_mongo
def test_spend_gives_back_what_it_took_and_release_returns_a_send(_require_mongo, monkeypatch):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import outbound_invites as oi
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")
    actor = {"id": "u-spend", "role": "barn_manager"}

    async def check():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[os.environ["DB_NAME"] + "_oi"]
        try:
            first = await oi.spend(db, actor=actor, barn_id="b-spend", address="a@example.com", kind="invite")
            assert first.keys and first.at
            with pytest.raises(oi.LimitReached) as refusal:
                await oi.spend(db, actor=actor, barn_id="b-spend", address="b@example.com", kind="invite")
            assert refusal.value.scope == "person"
            # the address budget it spent before the person budget refused was given back
            row = await db[oi.COLLECTION].find_one({"_id": dict(oi._keys(actor, "b-spend", "b@example.com"))["address"]})
            assert not (row or {}).get("hits")
            await oi.release(db, first)                      # the provider refused the first mail
            assert (await oi.spend(db, actor=actor, barn_id="b-spend", address="b@example.com", kind="invite")).keys
        finally:
            await client.drop_database(os.environ["DB_NAME"] + "_oi")
            client.close()
    asyncio.run(check())


@pytest.mark.requires_mongo
def test_an_editor_resend_spent_by_another_send_meanwhile_is_refused_not_held(_require_mongo, monkeypatch):
    """The editor's preflight check passed, then another send spent the budget before this one's spend: nothing was
    written, so the receipt reads as refused, with the limit's fixed words, never as held (uncertain)."""
    import httpx
    from core import outbound_invites as oi
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")

    async def raced_check(*_a, **_k):   # the check saw room; the budget went before this send's spend
        return None

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            made = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": UNKNOWN, "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-r1"))
            assert made.status_code == 200, made.text
            invite = await db.invites.find_one({"id": made.json()["result"]["id"]})
            monkeypatch.setattr(oi, "check", raced_check)
            resent = await c.post("/editor-commands/workspace_invite_action/resend", json=command(
                "workspace_invite_action", user["barn_id"], {"target_id": invite["id"]},
                await source(c, "workspace_invite_action", user["barn_id"]), request="workspace-request-r2"))
            assert resent.status_code == 200, resent.text
            body = resent.json()
            assert body["state"] == "rejected", body
            assert "invitation email in the last 24 hours" in str(body)   # the cap is 1 here
            after = await db.invites.find_one({"id": invite["id"]})
            assert after["token_hash"] == invite["token_hash"] and len(after["sends"]) == 1   # nothing written
    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_create_spent_by_another_send_meanwhile_is_refused_not_held(_require_mongo, monkeypatch):
    """As the form sends it: the create's preflight check saw room, then another send spent the last unit before this
    one's spend. Nothing was written (spend comes before the reservation and the invitation), so the receipt reads as
    refused with the limit's fixed words, never held (the #1454 rule)."""
    import httpx
    from core import outbound_invites as oi
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            first = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": "first@example.com", "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-c1"))
            assert first.status_code == 200 and first.json()["state"] == "completed", first.text
            real_check = oi.check

            async def raced_check(*_a, **_k):   # the form's check saw room; the last unit went before this spend
                return None
            monkeypatch.setattr(oi, "check", raced_check)
            second = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": UNKNOWN, "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-c2"))
            monkeypatch.setattr(oi, "check", real_check)
            assert second.status_code == 200, second.text
            body = second.json()
            assert body["state"] == "rejected" and body["rejection_code"] == "module_action_not_applied", body
            assert "invitation email in the last 24 hours" in body["message"]
            assert await db.invites.count_documents({"email": UNKNOWN}) == 0                  # nothing written
            assert await db.invitation_destination_claims.count_documents({}) == 1            # only the first's
            again = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": UNKNOWN, "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-c2"))
            assert again.json()["state"] == "rejected"   # a lost response reads the same refused receipt
    run_db(check)


@pytest.mark.requires_mongo
def test_a_send_the_provider_refuses_is_given_back_and_mails_no_guardian_copies(_require_mongo, monkeypatch):
    """CodeRabbit on #1461: a refused send is given back, so its guardian copies would go uncounted; they are skipped."""
    import httpx
    from core import minor_communication
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")
    copies = []

    async def tell(*_a, **kwargs):
        copies.append(kwargs.get("email"))
        return 0
    monkeypatch.setattr(minor_communication, "tell_guardians_of_invite", tell)
    outcome = {"status": "error"}

    async def mailer(**_kwargs):
        return dict(outcome)

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user, mailer=mailer)), base_url="http://test") as c:
            for n, email in enumerate(("refused@example.com", "next@example.com")):
                if n == 1:
                    outcome["status"] = "queued"
                made = await c.post("/editor-commands/workspace_invite/create", json=command(
                    "workspace_invite", user["barn_id"], {"email": email, "role": "horse_owner"},
                    await source(c, "workspace_invite", user["barn_id"]), request=f"workspace-request-g{n}"))
                assert made.status_code == 200 and made.json()["state"] == "completed", made.text
            # The refused first send was given back, so the cap of 1 still let the second go; only it told guardians.
            assert copies == ["next@example.com"]
    run_db(check)


@pytest.mark.requires_mongo
def test_a_database_failure_on_a_later_budget_still_returns_what_was_recorded(_require_mongo, monkeypatch):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import outbound_invites as oi
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    actor = {"id": "u-fail", "role": "barn_manager"}
    real = oi._spend_one

    async def flaky(db, key, cap, seconds, now):
        if key.startswith("person:"):
            raise RuntimeError("store down")
        return await real(db, key, cap, seconds, now)
    monkeypatch.setattr(oi, "_spend_one", flaky)

    async def check():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[os.environ["DB_NAME"] + "_oi2"]
        try:
            claim = await oi.spend(db, actor=actor, barn_id="b-fail", address="a@example.com", kind="invite")
            address_key = dict(oi._keys(actor, "b-fail", "a@example.com"))["address"]
            assert claim.keys == [address_key] and claim.at   # the address hit it recorded comes back with the claim
            await oi.release(db, claim)
            assert not ((await db[oi.COLLECTION].find_one({"_id": address_key})) or {}).get("hits")
        finally:
            await client.drop_database(os.environ["DB_NAME"] + "_oi2")
            client.close()
    asyncio.run(check())


@pytest.mark.requires_mongo
def test_an_editor_create_refused_by_its_own_re_check_is_refused_not_held(_require_mongo, monkeypatch):
    """The other window: the framework's preflight saw room, then the budget went before execute re-runs that check.
    The re-run's refusal also reads as refused, never held."""
    import httpx
    from core import outbound_invites as oi
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    calls = []

    async def second_check_refuses(*_a, **_k):   # first call: the framework's preflight; second: execute's re-run
        calls.append(1)
        if len(calls) >= 2:
            raise oi.LimitReached("person", 50, 600)
    monkeypatch.setattr(oi, "check", second_check_refuses)

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            made = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": UNKNOWN, "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-p1"))
            assert made.status_code == 200, made.text
            body = made.json()
            assert body["state"] == "rejected" and body["rejection_code"] == "module_action_not_applied", body
            assert len(calls) == 2 and await db.invites.count_documents({}) == 0
    run_db(check)
