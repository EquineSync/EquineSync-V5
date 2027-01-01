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
    assert abs(a["retry_after_seconds"] - b["retry_after_seconds"]) <= 60   # the two refusals are moments apart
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


def test_each_barn_has_its_own_budget_for_one_address(client, isolated_app_database, monkeypatch):
    """The owed mutant M4 (#1461): the address budget is per barn. One barn spending it on an address leaves another
    barn free to invite the same person."""
    from core.auth import create_token
    db = isolated_app_database
    _world(db, client)
    db.users.insert_one({"id": "manager-b", "email": "manager-b@example.com", "full_name": "Other Manager",
                         "role": "barn_manager", "barn_id": "barn_c103_b", "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "adult"})
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")
    made = _invite(client, UNKNOWN)
    assert made.status_code in (200, 201), made.text
    assert client.post(f"/api/invites/{made.json()['id']}/revoke", headers=MANAGER).status_code == 200
    _refused(_invite(client, UNKNOWN), "address")
    # The budget is the barn's, not the person's: a second manager of the same barn is refused for that address too.
    _refused(_invite(client, UNKNOWN, headers=_headers("manager2", "barn_manager")), "address")
    other = {"Authorization": f"Bearer {create_token('manager-b', 'barn_manager', 'barn_c103_b')}"}
    theirs = client.post("/api/invites", headers=other, json={"email": UNKNOWN, "role": "horse_owner", "barn_id": "barn_c103_b"})
    assert theirs.status_code in (200, 201), theirs.text


def test_a_paid_status_that_cannot_be_read_keeps_the_usual_limits(client, isolated_app_database, monkeypatch):
    """The owed mutant M7 (#1461): when the plan can't be read, the barn is treated as paid. A lookup failure never
    lowers anyone's limit to the never-paid number, and the usual limits still hold (it never lifts them either)."""
    from core import paywall_gate
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("OUTBOUND_INVITE_NEVER_PAID_CAP", "1")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "2")

    async def unreadable(db_, workspace_id):
        raise RuntimeError("synthetic plan read failure")
    monkeypatch.setattr(paywall_gate, "workspace_has_paid", unreadable)
    assert _invite(client, "a@example.com").status_code in (200, 201)
    assert _invite(client, "b@example.com").status_code in (200, 201)   # the never-paid 1 would refuse this
    _refused(_invite(client, "c@example.com"), "person")                 # the usual 2 still holds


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
                           "OUTBOUND_INVITE_PERSON_CAP": 50, "OUTBOUND_INVITE_BARN_CAP": 100,
                           "OUTBOUND_INVITE_NEVER_PAID_CAP": 100, "OUTBOUND_INVITE_PROVIDER_CAP": 20}


@pytest.mark.parametrize("paid", [True, False])
def test_the_founders_numbers_by_default_barn_100_person_50_provider_20_address_3_for_every_barn(monkeypatch, paid):
    """Founder answer 21p (15 Nov 2026): "Barn 100"; one person 50, one provider 20, the same address 3 stay. One number
    for every barn, paid or not ("lower while unpaid" was offered and not chosen), so no paid state is looked up."""
    import asyncio
    from core import outbound_invites as oi
    from core import paywall_gate
    looked = []

    async def has_paid(db, barn_id):
        looked.append(barn_id)
        return paid
    monkeypatch.setattr(paywall_gate, "workspace_has_paid", has_paid)
    staff = {"id": "m", "role": "barn_manager"}
    provider = {"id": "p", "role": "farrier"}
    assert asyncio.run(oi._caps(None, staff, BARN)) == {"address": 3, "person": 50, "barn": 100}
    assert asyncio.run(oi._caps(None, provider, None))["person"] == 20
    assert looked == []


def test_by_default_two_people_send_100_from_one_barn_and_a_third_is_held_at_the_barns_number(
        client, isolated_app_database):
    """The default numbers through the real app: one person stops at 50, the barn's people together at 100."""
    db = isolated_app_database
    _world(db, client)
    db.users.insert_one({"id": "manager3", "email": "manager3@example.com", "full_name": "Third Manager",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    second, third = _headers("manager2", "barn_manager"), _headers("manager3", "barn_manager")
    for n in range(50):
        assert _invite(client, f"first-{n}@example.com").status_code in (200, 201), n
    _refused(_invite(client, "first-50@example.com"), "person")
    for n in range(50):
        assert _invite(client, f"second-{n}@example.com", headers=second).status_code in (200, 201), n
    _refused(_invite(client, "third-0@example.com", headers=third), "barn")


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
    """The other window, with the real check: the framework's preflight check passes for real, another send then takes
    the last unit, and execute's re-run of the same check refuses. That refusal reads as refused, never held."""
    import httpx
    from core import outbound_invites as oi
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")
    real_check, calls, outcomes = oi.check, [], []

    async def real_then_spend(db, **kwargs):
        calls.append(1)
        try:
            await real_check(db, **kwargs)
            outcomes.append("passed")
        except oi.LimitReached:
            outcomes.append("refused")
            raise
        if len(calls) == 1:   # between the claim and execute, another send by the same person takes the last unit
            await oi.spend(db, actor=kwargs["actor"], barn_id=kwargs["barn_id"], address="someone-else@example.com", kind="invite")
    monkeypatch.setattr(oi, "check", real_then_spend)

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            made = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": UNKNOWN, "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-p1"))
            assert made.status_code == 200, made.text
            body = made.json()
            assert body["state"] == "rejected" and body["rejection_code"] == "module_action_not_applied", body
            assert outcomes == ["passed", "refused"] and await db.invites.count_documents({}) == 0
    run_db(check)


# ---------------------------------------------------------------- pins the lead asked for (13 Nov 2026)

def test_the_owner_record_invitation_is_counted(client, isolated_app_database, monkeypatch):
    from core import hlc_features
    from test_owner_record_invitation import _invite as owner_invite, _world as owner_world
    monkeypatch.setenv(hlc_features.ENV_VAR, "owner_invitations,identity_authority")
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")
    db = isolated_app_database
    owner_world(db)
    assert owner_invite(client).status_code in (200, 201)
    _refused(owner_invite(client), "address")


@pytest.mark.requires_mongo
def test_the_team_steps_staff_invite_command_at_its_cap_answers_with_the_wait(_require_mongo, monkeypatch):
    """As the Team step sends it: the onboarding command refuses with 429, the limit's words and Retry-After."""
    import httpx
    from test_onboarding_recovery_commands import actor, body, run_db, setup_app
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")

    async def check(db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, actor())), base_url="http://test") as c:
            first = await c.post("/onboarding/commands/staff-invite", json=body({"email": "groom@example.com", "role": "groom"}, request_id="request-0001"))
            assert first.status_code == 200, first.text
            refused = await c.post("/onboarding/commands/staff-invite", json=body({"email": "rider@example.com", "role": "groom"}, request_id="request-0002"))
            assert refused.status_code == 429, refused.text
            assert refused.json()["detail"]["code"] == "onboarding_command_rejected"
            assert refused.json()["detail"]["message"].startswith("You've sent 1 invitation email in the last 24 hours.")
            assert int(refused.headers["Retry-After"]) > 0
            assert await db.invites.count_documents({"email": "rider@example.com"}) == 0
    run_db(check)


@pytest.mark.requires_mongo
def test_the_staff_invite_commands_refusal_comes_from_its_preflight_not_from_the_send(_require_mongo, monkeypatch):
    """The owed mutant M17 (#1461): at the cap, the Team step's staff-invite command is refused by its preflight
    (routes/invites.py invite_setup_preflight), before the receipt is claimed and before the send path runs, so the
    refused request never reaches outbound_invites.spend. Without the preflight the send still refuses and the claim
    is released, so only the path differs, and this pins it."""
    import httpx
    from core import outbound_invites
    from test_onboarding_recovery_commands import actor, body, run_db, setup_app
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")
    real, spent = outbound_invites.spend, []

    async def counting(db_, **kw):
        spent.append(kw.get("address"))
        return await real(db_, **kw)
    monkeypatch.setattr(outbound_invites, "spend", counting)

    async def check(db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, actor())), base_url="http://test") as c:
            first = await c.post("/onboarding/commands/staff-invite", json=body({"email": "groom@example.com", "role": "groom"}, request_id="request-0001"))
            assert first.status_code == 200, first.text
            refused = await c.post("/onboarding/commands/staff-invite", json=body({"email": "rider@example.com", "role": "groom"}, request_id="request-0002"))
            assert refused.status_code == 429, refused.text
        assert spent == ["groom@example.com"], spent   # the refused request never reached the send
    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_at_its_cap_is_refused_before_its_claim_with_the_wait(_require_mongo, monkeypatch):
    """The ordinary case, no race: the editor's own preflight check answers 429 before anything is claimed, and
    core/editor_commands passes the wait on (Retry-After and retry_after_seconds), for create and for resend."""
    import httpx
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "2")

    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as c:
            made = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": UNKNOWN, "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-e1"))
            assert made.status_code == 200 and made.json()["state"] == "completed", made.text
            resent = await c.post("/editor-commands/workspace_invite_action/resend", json=command(
                "workspace_invite_action", user["barn_id"], {"target_id": made.json()["result"]["id"]},
                await source(c, "workspace_invite_action", user["barn_id"]), request="workspace-request-e2"))
            await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": "second@example.com", "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-e3"))
            created = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": "third@example.com", "role": "horse_owner"},
                await source(c, "workspace_invite", user["barn_id"]), request="workspace-request-e4"))
            for refused, scope_words in ((resent, "This address has already been sent 1 invitation email"),
                                         (created, "You've sent 2 invitation emails")):
                assert refused.status_code == 429, refused.text
                detail = refused.json()["detail"]
                assert detail["code"] == "editor_command_rejected" and detail["message"].startswith(scope_words)
                assert int(refused.headers["Retry-After"]) == detail["retry_after_seconds"] > 0
            assert await db.invites.count_documents({"email": "third@example.com"}) == 0
    run_db(check)


@pytest.mark.requires_mongo
def test_a_failure_after_the_write_and_before_the_mail_gives_the_send_back(_require_mongo, monkeypatch):
    """Resend rotates the link, then reads the barn before mailing: if that read fails nothing was mailed, so the send
    is given back."""
    import httpx
    from core import outbound_invites as oi
    from routes import invites as invites_routes
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")

    async def check(db):
        user = actor()
        await db.invites.insert_one({"id": "inv-fail", "barn_id": user["barn_id"], "email": UNKNOWN, "role": "horse_owner",
                                     "status": "pending", "invited_by_id": user["id"], "token_hash": "old", "sends": [],
                                     "expires_at": "2999-01-01T00:00:00+00:00", "created_at": "2026-11-01T00:00:00+00:00"})

        async def broken(*_a, **_k):
            raise RuntimeError("barn store down")
        monkeypatch.setattr(invites_routes, "find_barn_doc", broken)
        transport = httpx.ASGITransport(app=setup_app(db, user), raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            assert (await c.post("/invites/inv-fail/resend")).status_code == 500
        key = dict(oi._keys(user, user["barn_id"], UNKNOWN))["address"]
        assert not ((await db[oi.COLLECTION].find_one({"_id": key})) or {}).get("hits")
    run_db(check)


@pytest.mark.requires_mongo
def test_the_window_reopens_exactly_when_the_oldest_send_leaves_it(_require_mongo, monkeypatch):
    import asyncio
    import os
    from datetime import datetime, timedelta, timezone
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import outbound_invites as oi
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")
    # Far in the future on purpose: the counter row's expires_at follows this clock, and MongoDB's TTL sweep (about once a
    # minute, on the real clock) would delete a row dated in the past between the two spends (lead, 13 Nov 2026).
    t0 = datetime(2099, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    clock = {"now": t0}
    monkeypatch.setattr(oi, "_now", lambda: clock["now"])
    actor = {"id": "u-clock", "role": "barn_manager"}

    async def check():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[os.environ["DB_NAME"] + "_oi3"]
        try:
            await oi.spend(db, actor=actor, barn_id="b-clock", address="a@example.com", kind="invite")
            clock["now"] = t0 + timedelta(hours=1)
            with pytest.raises(oi.LimitReached) as refused:
                await oi.spend(db, actor=actor, barn_id="b-clock", address="a@example.com", kind="invite")
            assert refused.value.detail["retry_after_seconds"] == 23 * 3600
            assert refused.value.headers["Retry-After"] == str(23 * 3600)
            after = await oi.available_at(db, actor=actor, barn_id="b-clock", addresses=["a@example.com"])
            assert after == {"a@example.com": (t0 + timedelta(hours=24)).isoformat()}
            clock["now"] = t0 + timedelta(hours=24)   # the window is "after now minus 24h", so the oldest has left it
            assert (await oi.spend(db, actor=actor, barn_id="b-clock", address="a@example.com", kind="invite")).keys
        finally:
            await client.drop_database(os.environ["DB_NAME"] + "_oi3")
            client.close()
    asyncio.run(check())


def test_a_known_and_an_unknown_address_are_refused_alike_at_address_scope(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")
    known, unknown = _invite(client, KNOWN).json(), _invite(client, UNKNOWN).json()
    a = _refused(client.post(f"/api/invites/{known['id']}/resend", headers=MANAGER), "address")
    b = _refused(client.post(f"/api/invites/{unknown['id']}/resend", headers=MANAGER), "address")
    assert {k: v for k, v in a.items() if k != "retry_after_seconds"} == {k: v for k, v in b.items() if k != "retry_after_seconds"}
    assert abs(a["retry_after_seconds"] - b["retry_after_seconds"]) <= 60


@pytest.mark.parametrize("outcome", ["unknown", "error"])
@pytest.mark.parametrize("route", ["create", "resend", "guardian"])
def test_an_unknown_send_stays_counted_and_tells_guardians_a_refused_one_does_neither(client, isolated_app_database,
                                                                                      monkeypatch, route, outcome):
    """The routes mail with preserve_ambiguity: a timeout or 5xx after the provider may have taken the mail is "unknown"
    (counted, and the guardians are told, as on main); only a definite refusal is "error" (given back, no copies)."""
    import resend
    from resend.exceptions import ResendError
    from core import minor_communication, outbound_invites as oi
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("RESEND_API_KEY", "re_test_placeholder")
    copies = []

    async def tell(*_a, **kwargs):
        copies.append(kwargs.get("email"))
        return 0
    monkeypatch.setattr(minor_communication, "tell_guardians_of_invite", tell)
    if route == "resend":   # the invitation exists first (its own send logged in dev mode)
        monkeypatch.setenv("RESEND_API_KEY", "")
        made = _invite(client, UNKNOWN)
        monkeypatch.setenv("RESEND_API_KEY", "re_test_placeholder")
        copies.clear()

    def provider(_params):
        if outcome == "error":
            raise ResendError(422, "validation_error", "refused", "fix the request")
        raise TimeoutError("read timed out after the provider took the request")
    monkeypatch.setattr(resend.Emails, "send", provider)

    if route == "create":
        response, address = _invite(client, UNKNOWN), UNKNOWN
    elif route == "resend":
        response, address = client.post(f"/api/invites/{made.json()['id']}/resend", headers=MANAGER), UNKNOWN
    else:
        address = "guardian-route@example.com"
        response = client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                               json={"email": address, "relationship": "parent"})
    assert response.status_code in (200, 201), response.text
    assert response.json()["sends"][-1]["status"] == outcome
    key = dict(oi._keys({"id": "manager"}, BARN, address))["address"]
    hits = len(((db.outbound_invite_limits.find_one({"_id": key})) or {}).get("hits") or [])
    expected_hits = (1 if route == "resend" else 0) + (1 if outcome == "unknown" else 0)
    assert hits == expected_hits, (route, outcome, hits)
    assert copies == ([address] if outcome == "unknown" else [])


@pytest.mark.parametrize("route", ["create", "resend", "guardian"])
def test_a_template_that_fails_to_render_is_recorded_as_error_and_gives_its_send_back(client, isolated_app_database,
                                                                                     monkeypatch, route):
    """FF-29-R007 PR 1 (lead, Q1): the mailer answers a template that fails to render as "error" (render_failed) and
    hands nothing to the provider. Each route then answers 200, records "error", gives its send back and tells no
    guardian, as for a refusal. On main the render raised out of the route: a 500, with the send still counted."""
    import mailer
    import resend
    from core import minor_communication, outbound_invites as oi
    db = isolated_app_database
    _world(db, client)
    copies, handed = [], []

    async def tell(*_a, **kwargs):
        copies.append(kwargs.get("email"))
        return 0
    monkeypatch.setattr(minor_communication, "tell_guardians_of_invite", tell)
    if route == "resend":   # the invitation exists first (its own send logged in dev mode, and counted)
        made = _invite(client, UNKNOWN)
        assert made.status_code == 200, made.text
        copies.clear()
    monkeypatch.setenv("RESEND_API_KEY", "re_test_placeholder")
    monkeypatch.setattr(resend.Emails, "send", lambda params: handed.append(params) or {"id": "never-used"})
    real = mailer._load_template
    monkeypatch.setattr(mailer, "_load_template",
                        lambda name: "<style>p { color: red }</style>" if name == "onboarding_invite" else real(name))
    # What the app answers to an error raised out of a route (500), rather than the error raised into this test.
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)

    if route == "create":
        response, address = _invite(client, UNKNOWN), UNKNOWN
    elif route == "resend":
        response, address = client.post(f"/api/invites/{made.json()['id']}/resend", headers=MANAGER), UNKNOWN
    else:
        address = "guardian-route@example.com"
        response = client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                               json={"email": address, "relationship": "parent"})
    assert response.status_code == 200, response.text
    assert response.json()["sends"][-1]["status"] == "error"
    assert db.invites.find_one({"email": address})["sends"][-1]["status"] == "error"
    key = dict(oi._keys({"id": "manager"}, BARN, address))["address"]
    hits = len(((db.outbound_invite_limits.find_one({"_id": key})) or {}).get("hits") or [])
    assert hits == (1 if route == "resend" else 0), (route, hits)   # only the earlier dev-mode send stays counted
    assert copies == [] and handed == []
