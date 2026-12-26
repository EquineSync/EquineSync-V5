"""Free-period slice 2: an account a platform administrator sets up with a free period, its set-password link, and the
link sent again (routes/admin_billing_actions.py, core/admin_setup.py).

The design on #1928 (7648275355), the lead's answer to it (7648678475) and the lead's answers on #1670 (7881200950):
- ``POST /admin/billing/free-periods/set-up`` creates the account (a facility as a barn owner on a barn plan, a trainer
  on a trainer plan) with no usable password, gives it the free period on its own workspace, and mails it a link to
  set its password, valid ``ADMIN_SETUP_LINK_TTL_HOURS`` (default 168; only the set-up passes it).
- The account is recorded ``signup_source: "admin_setup"``, which the paywall gate reads as it reads a sign-up.
- "No usable password" is the hash itself: ``core/admin_setup.MARKER`` and hex, which bcrypt cannot read, so signing in
  fails as a wrong password does. A password set through a reset token while the hash still carries it verifies the
  address, in the same write.
- ``POST /admin/billing/free-periods/{id}/set-up-link`` sends a new link while the holder is a set-up account, not
  deleted, with the marker still in place; the older link stops working. Otherwise 409.
- Both spend the outbound-invite cap's ``admin_setup`` kind, with no barn: a refused send answers 429 and sends nothing.

Real Mongo. The admin billing router alone for the routes; the real app for sign-in and the password-reset pages.
"""
from __future__ import annotations

import asyncio
import importlib
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import audit
from core.billing_workspace import personal_workspace_id
from core.mongo import mongo_client_kwargs
from privileged_session_support import proven_verdict

SUPER = {"id": "sa-1", "role": "admin", "barn_id": "hq", "email": "sa-1@equinesync.test",
         "platform_role": "super_admin", "_privileged_session": proven_verdict()}
OTHER_SUPER = {**SUPER, "id": "sa-9"}
BILLING_ADMIN = {**SUPER, "id": "ba-1", "platform_role": "billing_admin"}
STALE_STEP_UP = {**SUPER, "id": "sa-2", "_privileged_session": proven_verdict(step_up=False)}
TAKEN = {"id": "taken-1", "email": "taken@example.com", "full_name": "Already Here", "role": "barn_owner",
         "workspace": "private", "email_verified": True}
WHY = "Pilot facility, free through the spring"
SET_UP = "/api/admin/billing/free-periods/set-up"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
END = datetime(2027, 3, 1, 17, 0, tzinfo=timezone.utc)
END_TEXT = "2027-03-01T17:00:00Z"
FACILITY = {"full_name": "Spring Meadow Farm", "email": "Owner@Spring-Meadow.com", "kind": "facility",
            "plan_tier_code": "starter_barn", "ends_at": END_TEXT, "reason": WHY}
TRAINER = {"full_name": "Robin Trainer", "email": "robin@trainers.com", "kind": "trainer",
           "plan_tier_code": "trainer_lesson_15", "ends_at": END_TEXT, "reason": WHY}


def setup_module_of():
    return importlib.import_module("core.admin_setup")


class Clock:
    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    import mailer
    monkeypatch.setattr(audit, "_state", deepcopy(audit._state))
    monkeypatch.setenv("FINANCE_FEATURES", "free_period")
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.test")
    for name in ("IDENTITY_FEATURES", "PAYWALL_GATE_DISABLED", "ADMIN_SETUP_LINK_TTL_HOURS", "RENDER_SERVICE_ID",
                 "RECOVERY_FRONTEND_ORIGIN", "RECOVERY_FRONTEND_SERVICE_ID", "OUTBOUND_INVITE_ADDRESS_CAP",
                 "OUTBOUND_INVITE_PERSON_CAP"):
        monkeypatch.delenv(name, raising=False)

    def run(scenario, user=SUPER, at=NOW, answer=None):
        clock = Clock(at)
        monkeypatch.setattr(importlib.import_module("core.free_periods"), "now", clock)
        mail = []

        async def deliver(*, to, subject, template, variables, base="_base", **kwargs):
            mail.append({"to": to, "subject": subject, "template": template, "variables": dict(variables),
                         "html": mailer.render(template, variables, base=base)})
            return answer(len(mail)) if answer else {"status": "sent", "id": f"msg_{len(mail)}"}
        monkeypatch.setattr(mailer, "send", deliver)

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_free_period_set_up_" + uuid.uuid4().hex]
            monkeypatch.setattr(audit, "db", db)
            try:
                from core import tenancy
                await tenancy.ensure_barn_id_index(db)
                await db.users.insert_one(dict(TAKEN, barn_id=personal_workspace_id(TAKEN)))
                from routes.admin_billing_actions import build_router
                who = {"user": user}

                async def current():
                    return dict(who["user"])
                app = FastAPI()
                app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    api.clock, api.who, api.mail = clock, who, mail
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def code(response):
    return response.json()["detail"]["code"]


def link_token(message):
    import re
    from urllib.parse import parse_qs, urlsplit
    for href in re.findall(r'href="([^"]+)"', message["html"]):
        url = urlsplit(href)
        if url.path == "/reset-password":
            return parse_qs(url.query)["token"][0]
    pytest.fail("no set-password link in the message")


async def reset_tokens(db, user_id):
    return await db.auth_tokens.find({"user_id": user_id, "purpose": "password_reset"}, {"_id": 0}).to_list(50)


async def reset_tokens_unused(db, user_id, raw):
    """Whether the link carrying ``raw`` still works: its token is unused."""
    from core.auth_tokens import _hash
    row = await db.auth_tokens.find_one({"user_id": user_id, "token_hash": _hash(raw)}, {"_id": 0, "used": 1})
    return bool(row) and row["used"] is False


# --- the set-up --------------------------------------------------------------------------------------------------

def test_a_facility_is_set_up_as_a_barn_owner_with_a_free_barn_plan_and_a_link_to_set_its_password(on_mongo):
    async def scenario(db, api):
        answer = await api.post(SET_UP, json=FACILITY)
        assert answer.status_code == 200, answer.text
        body = answer.json()
        person = await db.users.find_one({"email": "owner@spring-meadow.com"}, {"_id": 0})
        assert person is not None, "the address is stored in lower case, as sign-up stores it"
        assert (person["role"], person["role_status"], person["signup_source"], person["workspace"]) == (
            "barn_owner", "active", "admin_setup", "private")
        assert person["barn_id"] == personal_workspace_id(person)
        assert (person["membership_tier"], person["subscription_plan_code"]) == ("starter_barn", "starter_barn")
        assert person["email_verified"] is False and person["full_name"] == "Spring Meadow Farm"
        assert person["password_hash"].startswith(setup_module_of().MARKER)
        row = await db.subscriptions.find_one({"id": body["free_period"]["id"]}, {"_id": 0})
        assert (row["barn_id"], row["owner_user_id"], row["plan_tier_code"], row["billing_provider"]) == (
            person["barn_id"], person["id"], "starter_barn", "comped")
        assert row["free_period_ends_at"] == row["current_period_end"] == "2027-03-01T17:00:00.000000+00:00"
        assert body["account"] == {"id": person["id"], "email": "owner@spring-meadow.com", "link_sent": True}
        steps = await db.billing_actions.find({"subscription_id": row["id"]}, {"_id": 0}).to_list(10)
        assert [s["action"] for s in steps] == ["free_period.set_up"]
        [message] = api.mail
        assert (message["to"], message["subject"], message["template"]) == (
            "owner@spring-meadow.com", "Your EquineSync account is ready", "admin_setup")
        html = message["html"]
        assert "Set Your Password" in html and "Set Password" in html
        assert ("The EquineSync team has set up an account for you, with a free Starter Barn plan until "
                "Mar 1, 2027, 5:00 PM UTC. Choose a password to sign in.") in html
        assert "This link is valid for <strong" in html and "7 days" in html
        assert 'If it expires, choose "Forgot Your Password?" on the sign-in page to get a new one.' in html
        assert "If you weren't expecting this, you can ignore this email; nothing is charged." in html
        [token] = await reset_tokens(db, person["id"])
        lifetime = datetime.fromisoformat(token["expires_at"]) - datetime.fromisoformat(token["created_at"])
        assert abs(lifetime - timedelta(hours=168)) < timedelta(minutes=1), lifetime
        assert link_token(message)
    on_mongo(scenario)


def test_a_trainer_is_set_up_on_a_trainer_plan_on_their_own_workspace(on_mongo):
    async def scenario(db, api):
        answer = await api.post(SET_UP, json=TRAINER)
        assert answer.status_code == 200, answer.text
        person = await db.users.find_one({"email": "robin@trainers.com"}, {"_id": 0})
        assert (person["role"], person["signup_source"], person["subscription_plan_code"]) == (
            "trainer", "admin_setup", "trainer_lesson_15")
        row = await db.subscriptions.find_one({"id": answer.json()["free_period"]["id"]}, {"_id": 0})
        assert (row["barn_id"], row["owner_user_id"], row["plan_tier_code"]) == (
            personal_workspace_id(person), person["id"], "trainer_lesson_15")
        assert "with a free Trainer + Lesson Program - 15 Participants plan until" in api.mail[0]["html"]
    on_mongo(scenario)


def test_with_plan_names_on_the_set_up_mail_and_a_link_sent_again_name_the_trainer_plan_by_its_new_name(
        on_mongo, monkeypatch):
    """PR G: FINANCE_FEATURES=plan_names renames the three trainer plans wherever the app names one, this mail too."""
    monkeypatch.setenv("FINANCE_FEATURES", "free_period,plan_names")

    async def scenario(db, api):
        answer = await api.post(SET_UP, json=TRAINER)
        assert answer.status_code == 200, answer.text
        again = await api.post(link_route(answer.json()["free_period"]["id"]))
        assert again.status_code == 200, again.text
        assert len(api.mail) == 2
        for message in api.mail:
            assert "with a free Trainer Lessons 15 plan until" in message["html"]
            assert "Lesson Program" not in message["html"]
    on_mongo(scenario)


def test_the_link_lasts_the_set_ups_own_setting_and_an_ordinary_reset_keeps_its_own(on_mongo, monkeypatch):
    from core import config
    assert config.admin_setup_link_ttl_hours({}) == 168
    assert config.admin_setup_link_ttl_hours({"ADMIN_SETUP_LINK_TTL_HOURS": "24"}) == 24
    assert config.admin_setup_link_ttl_hours({"ADMIN_SETUP_LINK_TTL_HOURS": "720"}) == 720     # thirty days, the cap
    assert config.admin_setup_link_ttl_hours({"ADMIN_SETUP_LINK_TTL_HOURS": "721"}) == 720
    assert config.admin_setup_link_ttl_hours({"ADMIN_SETUP_LINK_TTL_HOURS": "100000"}) == 720
    assert config.admin_setup_link_ttl_hours({"ADMIN_SETUP_LINK_TTL_HOURS": "0"}) == 1
    assert config.password_reset_ttl_hours({"ADMIN_SETUP_LINK_TTL_HOURS": "24"}) == 1
    monkeypatch.setenv("ADMIN_SETUP_LINK_TTL_HOURS", "24")

    async def scenario(db, api):
        assert (await api.post(SET_UP, json=TRAINER)).status_code == 200
        person = await db.users.find_one({"email": "robin@trainers.com"}, {"_id": 0})
        [token] = await reset_tokens(db, person["id"])
        lifetime = datetime.fromisoformat(token["expires_at"]) - datetime.fromisoformat(token["created_at"])
        assert abs(lifetime - timedelta(hours=24)) < timedelta(minutes=1)
        assert ">1 day<" in api.mail[0]["html"]
    on_mongo(scenario)


@pytest.mark.parametrize("kind,plan,refusal", [
    ("facility", "trainer_no_lesson", "free_period_set_up_plan"), ("trainer", "advanced_barn", "free_period_set_up_plan"),
    ("facility", "individual_owner", "free_period_plan"), ("trainer", "free", "free_period_plan")])
def test_a_plan_of_the_other_kind_or_no_free_period_plan_is_refused_and_nothing_is_written(on_mongo, kind, plan, refusal):
    async def scenario(db, api):
        answer = await api.post(SET_UP, json={**FACILITY, "kind": kind, "plan_tier_code": plan})
        assert answer.status_code == 422, answer.text
        assert code(answer) == refusal
        assert await db.users.count_documents({"signup_source": "admin_setup"}) == 0
        assert await db.subscriptions.count_documents({}) == 0 and api.mail == []
    on_mongo(scenario)


def test_an_address_that_already_has_an_account_is_refused_whatever_its_case(on_mongo):
    async def scenario(db, api):
        answer = await api.post(SET_UP, json={**FACILITY, "email": "Taken@Example.com"})
        assert answer.status_code == 409 and code(answer) == "free_period_set_up_account_exists", answer.text
        assert "POST /api/admin/billing/free-periods" in answer.json()["detail"]["message"]
        assert await db.users.count_documents({}) == 1 and api.mail == []
    on_mongo(scenario)


def test_two_set_ups_for_one_address_at_once_make_one_account(on_mongo, monkeypatch):
    # Both pass the read before the write. Inside the transaction, each writes the address's key, so the second
    # conflicts with the first and is tried again once the first has committed, when it finds the account.
    from core import comped_plans
    grant = comped_plans.apply_grant

    async def slow_grant(*args, **kwargs):
        await asyncio.sleep(0.5)
        return await grant(*args, **kwargs)
    monkeypatch.setattr(comped_plans, "apply_grant", slow_grant)

    async def scenario(db, api):
        first, second = await asyncio.gather(api.post(SET_UP, json=FACILITY), api.post(SET_UP, json=FACILITY))
        assert sorted([first.status_code, second.status_code]) == [200, 409], (first.text, second.text)
        refused = first if first.status_code == 409 else second
        assert code(refused) == "free_period_set_up_account_exists"
        assert await db.users.count_documents({"email": "owner@spring-meadow.com"}) == 1
        assert await db.subscriptions.count_documents({}) == 1 and len(api.mail) == 1
    on_mongo(scenario)


def test_the_address_key_holds_a_keyed_hash_never_the_address(on_mongo):
    # The key outlives a deleted account, so it keeps only what the conflict needs: a keyed hash of the address, as
    # the outbound-invite counters keep (auth_abuse.identifier_tag).
    from core.auth_abuse import identifier_tag
    async def scenario(db, api):
        assert (await api.post(SET_UP, json=FACILITY)).status_code == 200
        keys = await db[setup_module_of().ADDRESS_KEYS].find({}).to_list(10)
        assert [k["_id"] for k in keys] == [identifier_tag("owner@spring-meadow.com")]
        assert all("spring-meadow" not in str(k).lower() for k in keys), keys
    on_mongo(scenario)


def test_an_end_the_grant_refuses_is_refused_here_too(on_mongo):
    async def scenario(db, api):
        answer = await api.post(SET_UP, json={**FACILITY, "ends_at": "2026-12-14T11:00:00Z"})
        assert answer.status_code == 422 and code(answer) == "free_period_end_not_future"
        assert await db.users.count_documents({}) == 1 and api.mail == []
    on_mongo(scenario)


@pytest.mark.parametrize("who,status", [(BILLING_ADMIN, 403), (STALE_STEP_UP, 403)], ids=["billing_admin", "stale"])
def test_only_a_super_admin_with_step_up_sets_one_up_or_sends_its_link_again(on_mongo, who, status):
    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        api.who["user"] = who
        answer = await api.post(SET_UP, json=TRAINER)
        assert answer.status_code == status, answer.text
        answer = await api.post(link_route(first["free_period"]["id"]))
        assert answer.status_code == status, answer.text
        assert await db.users.count_documents({}) == 2 and len(api.mail) == 1
        assert [t["used"] for t in await reset_tokens(db, first["account"]["id"])] == [False]
    on_mongo(scenario)


def test_with_the_switch_off_neither_route_exists(on_mongo, monkeypatch):
    async def scenario(db, api):
        monkeypatch.setenv("FINANCE_FEATURES", "")
        assert (await api.post(SET_UP, json=FACILITY)).status_code == 404
        assert (await api.post("/api/admin/billing/free-periods/comp_x/set-up-link")).status_code == 404
    on_mongo(scenario)


def test_the_person_budget_refuses_the_next_set_up_with_429_and_writes_and_sends_nothing(on_mongo, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")       # the suite runs with it off; the cap spends only when on
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")

    async def scenario(db, api):
        assert (await api.post(SET_UP, json=FACILITY)).status_code == 200
        answer = await api.post(SET_UP, json=TRAINER)
        assert answer.status_code == 429, answer.text
        assert answer.json()["detail"]["code"] == "invitation_mail_limit"
        assert await db.users.count_documents({"email": "robin@trainers.com"}) == 0
        assert len(api.mail) == 1
        api.who["user"] = OTHER_SUPER       # the budget is the administrator's own
        assert (await api.post(SET_UP, json=TRAINER)).status_code == 200
    on_mongo(scenario)


def test_a_set_up_that_fails_before_its_write_gives_the_budget_back(on_mongo, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")
    from core import comped_plans
    snapshot = comped_plans._plan_snapshot
    calls = []

    async def failing_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the plan catalogue could not be read")
        return await snapshot(*args, **kwargs)
    monkeypatch.setattr(comped_plans, "_plan_snapshot", failing_once)

    async def scenario(db, api):
        with pytest.raises(RuntimeError):
            await api.post(SET_UP, json=FACILITY)
        assert await db.users.count_documents({"email": "owner@spring-meadow.com"}) == 0 and api.mail == []
        answer = await api.post(SET_UP, json=FACILITY)
        assert answer.status_code == 200, answer.text
    on_mongo(scenario)


def test_a_link_the_mail_service_refuses_leaves_the_account_says_so_and_gives_the_budget_back(on_mongo, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_PERSON_CAP", "1")

    async def scenario(db, api):
        answer = await api.post(SET_UP, json=FACILITY)
        assert answer.status_code == 200, answer.text
        assert answer.json()["account"]["link_sent"] is False
        assert await db.users.count_documents({"email": "owner@spring-meadow.com"}) == 1
        # Nothing was mailed, so the administrator's one send is given back: the next set-up is not refused.
        assert (await api.post(SET_UP, json=TRAINER)).status_code == 200
    on_mongo(scenario, answer=lambda n: {"status": "error"} if n == 1 else {"status": "sent", "id": "m"})


# --- the link sent again -----------------------------------------------------------------------------------------

def link_route(row_id):
    return f"/api/admin/billing/free-periods/{row_id}/set-up-link"


def test_the_link_is_sent_again_and_the_older_one_stops_working(on_mongo):
    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        answer = await api.post(link_route(first["free_period"]["id"]))
        assert answer.status_code == 200, answer.text
        assert answer.json()["account"]["link_sent"] is True
        assert len(api.mail) == 2 and api.mail[1]["template"] == "admin_setup"
        assert await reset_tokens_unused(db, first["account"]["id"], link_token(api.mail[1]))
        assert not await reset_tokens_unused(db, first["account"]["id"], link_token(api.mail[0]))
        tokens = await reset_tokens(db, first["account"]["id"])
        assert sorted(t["used"] for t in tokens) == [False, True]
        from core.password_reset_sessions import reset_sessions
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            await reset_sessions(db, link_token(api.mail[0]), "$2b$12$" + "x" * 53, datetime.now(timezone.utc))
        steps = await db.billing_actions.find({"subscription_id": first["free_period"]["id"]}, {"_id": 0}).to_list(10)
        assert [s["action"] for s in steps] == ["free_period.set_up", "free_period.set_up_link"]
    on_mongo(scenario)


def test_no_link_is_sent_once_a_password_is_set_or_to_an_account_not_set_up_here(on_mongo):
    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        from core.password_reset_sessions import reset_sessions
        await reset_sessions(db, link_token(api.mail[0]), "$2b$12$" + "y" * 53, datetime.now(timezone.utc))
        answer = await api.post(link_route(first["free_period"]["id"]))
        assert answer.status_code == 409 and code(answer) == "free_period_set_up_link_not_needed", answer.text
        granted = await api.post("/api/admin/billing/free-periods", json={
            "plan_tier_code": "starter_barn", "user_id": "taken-1", "ends_at": END_TEXT, "reason": WHY})
        assert granted.status_code == 200, granted.text
        answer = await api.post(link_route(granted.json()["free_period"]["id"]))
        assert answer.status_code == 409 and code(answer) == "free_period_set_up_link_not_needed"
        assert (await api.post(link_route("comp_nowhere"))).status_code == 404
        assert len(api.mail) == 1
    on_mongo(scenario)


@pytest.mark.parametrize("how", ["ended", "past_its_end"])
def test_no_link_is_sent_for_a_free_period_not_in_force_whose_end_the_email_would_name(on_mongo, how):
    # The email says the plan is free until the free period's end, so it is not sent once that is not so. The holder
    # still has "Forgot Your Password?" on the sign-in page.
    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        row_id = first["free_period"]["id"]
        if how == "ended":
            ended = await api.post(f"/api/admin/billing/free-periods/{row_id}/end", json={"reason": WHY})
            assert ended.status_code == 200, ended.text
        else:
            api.clock.at = END + timedelta(minutes=1)
        answer = await api.post(link_route(row_id))
        assert answer.status_code == 409 and code(answer) == "free_period_set_up_link_not_in_force", answer.text
        assert "Forgot Your Password?" in answer.json()["detail"]["message"]
        assert len(api.mail) == 1
        assert [t["used"] for t in await reset_tokens(db, first["account"]["id"])] == [False]
    on_mongo(scenario)


def test_two_links_sent_again_at_once_leave_the_later_one_working(on_mongo, monkeypatch):
    # Each send voids only the links that existed before it, so the second does not void the first's, and the first
    # does not void the second's: the later link works. (The screen's Send Again after a lost answer can do this.)
    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        import mailer
        deliver = mailer.send

        async def slow(**kwargs):
            await asyncio.sleep(0.3)
            return await deliver(**kwargs)
        monkeypatch.setattr(mailer, "send", slow)
        route = link_route(first["free_period"]["id"])
        one, two = await asyncio.gather(api.post(route), api.post(route))
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert len(api.mail) == 3
        tokens = sorted(await reset_tokens(db, first["account"]["id"]), key=lambda t: t["created_at"])
        # The set-up's link, sent before both, stops working, and the link issued last always works. Whether the
        # first of the two also still works depends on whether the second read the links before it was issued.
        assert tokens[0]["used"] is True and tokens[-1]["used"] is False, tokens
        from core.auth_tokens import _hash
        later = [m for m in api.mail[1:] if _hash(link_token(m)) == tokens[-1]["token_hash"]]
        assert len(later) == 1 and await reset_tokens_unused(db, first["account"]["id"], link_token(later[0]))
    on_mongo(scenario)


def test_a_link_sent_again_with_no_page_to_send_it_to_keeps_the_older_link(on_mongo, monkeypatch):
    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        monkeypatch.delenv("APP_BASE_URL")
        answer = await api.post(link_route(first["free_period"]["id"]))
        assert answer.status_code == 200 and answer.json()["account"]["link_sent"] is False, answer.text
        assert len(api.mail) == 1
        assert await reset_tokens_unused(db, first["account"]["id"], link_token(api.mail[0]))
    on_mongo(scenario)


def test_the_address_budget_refuses_a_link_sent_again_with_429_and_the_older_link_still_works(on_mongo, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")

    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        answer = await api.post(link_route(first["free_period"]["id"]))
        assert answer.status_code == 429 and answer.json()["detail"]["code"] == "invitation_mail_limit", answer.text
        assert len(api.mail) == 1
        assert [t["used"] for t in await reset_tokens(db, first["account"]["id"])] == [False]
    on_mongo(scenario)


def test_a_link_sent_again_that_the_mail_service_refuses_says_so_and_gives_the_budget_back(on_mongo, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "2")

    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        refused = await api.post(link_route(first["free_period"]["id"]))
        assert refused.status_code == 200 and refused.json()["account"]["link_sent"] is False, refused.text
        assert refused.json()["audit_outcome"] == "failed" and refused.json()["action"] is None
        # Nothing new reached the holder, so the link sent before still works, and the history has no new step.
        assert await reset_tokens_unused(db, first["account"]["id"], link_token(api.mail[0]))
        steps = await db.billing_actions.find({"subscription_id": first["free_period"]["id"]}, {"_id": 0}).to_list(10)
        assert [s["action"] for s in steps] == ["free_period.set_up"]
        # Nothing was mailed, so the address's second send is given back: the next one is not refused.
        again = await api.post(link_route(first["free_period"]["id"]))
        assert again.status_code == 200 and again.json()["account"]["link_sent"] is True, again.text
    on_mongo(scenario, answer=lambda n: {"status": "error"} if n == 2 else {"status": "sent", "id": f"m{n}"})


@pytest.mark.parametrize("ended", [{"disabled": True}, {"account_status": "suspended"}], ids=["disabled", "suspended"])
def test_the_record_offers_no_link_for_a_login_nobody_can_use(on_mongo, ended):
    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        await db.users.update_one({"id": first["account"]["id"]}, {"$set": ended})
        record = (await api.get(f"/api/admin/billing/free-periods/{first['free_period']['id']}")).json()
        assert record["set_up_link_pending"] is False
        answer = await api.post(link_route(first["free_period"]["id"]))
        assert answer.status_code == 409 and code(answer) == "free_period_set_up_link_not_needed", answer.text
    on_mongo(scenario)


def test_the_record_says_whether_its_holder_still_has_to_set_a_password(on_mongo):
    async def scenario(db, api):
        first = (await api.post(SET_UP, json=FACILITY)).json()
        record = (await api.get(f"/api/admin/billing/free-periods/{first['free_period']['id']}")).json()
        assert record["set_up_link_pending"] is True
        from core.password_reset_sessions import reset_sessions
        await reset_sessions(db, link_token(api.mail[0]), "$2b$12$" + "z" * 53, datetime.now(timezone.utc))
        record = (await api.get(f"/api/admin/billing/free-periods/{first['free_period']['id']}")).json()
        assert record["set_up_link_pending"] is False
    on_mongo(scenario)


@pytest.mark.parametrize("change,pending", [
    ({}, True),
    ({"account_status": "deleted"}, False),
    ({"account_status": " Deleted "}, False),
    ({"deleted_at": "2026-12-15T00:00:00+00:00"}, False),
    ({"account_status": "suspended"}, False),
    ({"account_status": "disabled"}, False),
    ({"disabled": True}, False),
    ({"signup_source": "marketplace"}, False),
    ({"signup_source": None}, False),
    ({"password_hash": "$2b$12$" + "q" * 53}, False),
], ids=["set_up", "deleted", "deleted_spaced", "deleted_at", "suspended", "disabled", "disabled_flag", "signed_up",
        "no_source", "password_set"])
def test_a_link_is_pending_only_for_a_set_up_account_not_deleted_with_the_marker_in_place(change, pending):
    # Account deletion writes its own hash, so a deleted account loses the marker too; the record's status is
    # checked as well (any login nobody can use: deleted, suspended or disabled), and an account that signed up
    # itself never gets a set-up link, whatever its hash says.
    person = {"id": "p-1", "signup_source": "admin_setup", "password_hash": setup_module_of().marker_hash(), **change}
    assert setup_module_of().link_pending(person) is pending
    assert setup_module_of().link_pending(None) is False


def test_the_name_an_administrator_typed_is_escaped_in_the_email(on_mongo):
    async def scenario(db, api):
        answer = await api.post(SET_UP, json={**FACILITY, "full_name": 'Ann <a href="https://x.test">Smith</a>'})
        assert answer.status_code == 200, answer.text
        html = api.mail[0]["html"]
        assert "Hello Ann &lt;a href=&quot;https://x.test&quot;&gt;Smith&lt;/a&gt;," in html
        assert "https://x.test" not in html.replace("&quot;https://x.test&quot;", "")
    on_mongo(scenario)


# --- the marker, the reset pages and sign-in (the real app) ---------------------------------------------------------

def _set_up_account(db, email="setup-person@example.com", verified=False):
    person = {"id": "setup-" + uuid.uuid4().hex[:8], "email": email, "full_name": "Set Up Person",
              "role": "trainer", "role_status": "active", "workspace": "private", "signup_source": "admin_setup",
              "email_verified": verified, "password_hash": setup_module_of().marker_hash(),
              "membership_tier": "trainer_no_lesson", "subscription_plan_code": "trainer_no_lesson",
              "created_at": "2026-12-14T12:00:00+00:00"}
    person["barn_id"] = personal_workspace_id(person)
    db.users.insert_one(dict(person))
    return person


def test_the_set_password_mail_is_logged_as_the_other_link_mails_are(monkeypatch, caplog):
    # With no mail service, an ordinary message's log line names its address and a preview; a link mail's does not.
    import logging
    import mailer
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    with caplog.at_level(logging.INFO):
        sent = asyncio.run(mailer.send(to="owner@spring-meadow.com", subject=setup_module_of().SUBJECT,
                                       template=setup_module_of().TEMPLATE, base="_base_auth",
                                       variables={"full_name": "Owner", "plan_name": "Starter Barn",
                                                  "end_date": "Mar 1, 2027, 5:00 PM UTC",
                                                  "set_up_url": "https://app.example.test/reset-password?token=t",
                                                  "ttl_label": "7 days"}))
    assert sent["status"] == "dev_logged"
    assert "recovery message undelivered" in caplog.text
    assert "spring-meadow" not in caplog.text and "token=" not in caplog.text


def test_the_marker_is_a_hash_bcrypt_cannot_read_and_no_deletion_mark():
    marker = setup_module_of()
    first, second = marker.marker_hash(), marker.marker_hash()
    assert first.startswith(marker.MARKER) and first != second
    assert marker.is_marked(first) and not marker.is_marked("!" + "a" * 64) and not marker.is_marked(None)
    from core.auth import verify_pwd
    assert verify_pwd("anything", first) is False


def test_signing_in_to_a_set_up_account_fails_as_a_wrong_password_does(client, isolated_app_database):
    person = _set_up_account(isolated_app_database)
    from core.auth import hash_pwd
    isolated_app_database.users.insert_one({"id": "plain-1", "email": "plain@example.com", "role": "trainer",
                                            "password_hash": hash_pwd("right-password-1"), "email_verified": True})
    marked = client.post("/api/auth/login", json={"email": person["email"], "password": "whatever-it-is"})
    wrong = client.post("/api/auth/login", json={"email": "plain@example.com", "password": "not-the-password"})
    assert marked.status_code == wrong.status_code and marked.status_code < 500, marked.text
    assert marked.json()["detail"] == wrong.json()["detail"]


def test_forgot_password_mails_a_set_up_account_and_its_link_verifies_the_address(
        client, isolated_app_database, recovery_inbox):
    person = _set_up_account(isolated_app_database)
    assert client.post("/api/auth/forgot-password", json={"email": person["email"]}).status_code == 200
    token = recovery_inbox(person["email"], "/reset-password")
    answer = client.post("/api/auth/reset-password", json={"token": token, "new_password": "a-new-password-1"})
    assert answer.status_code == 200, answer.text
    row = isolated_app_database.users.find_one({"id": person["id"]})
    assert row["email_verified"] is True
    assert not setup_module_of().is_marked(row["password_hash"])


def test_the_first_password_binds_what_was_addressed_to_the_inbox_as_verifying_it_does(
        client, isolated_app_database, recovery_inbox):
    from core import provider_client_requests as requests
    person = _set_up_account(isolated_app_database)
    isolated_app_database[requests.COLLECTION].insert_one({
        "id": "pcr-1", "owner_email": person["email"], "owner_user_id": None, "status": requests.STATUS_PENDING,
        "expires_at": "2099-01-01T00:00:00+00:00"})
    assert client.post("/api/auth/forgot-password", json={"email": person["email"]}).status_code == 200
    token = recovery_inbox(person["email"], "/reset-password")
    answer = client.post("/api/auth/reset-password", json={"token": token, "new_password": "a-new-password-1"})
    assert answer.status_code == 200, answer.text
    assert isolated_app_database[requests.COLLECTION].find_one({"id": "pcr-1"})["owner_user_id"] == person["id"]


def test_an_ordinary_reset_leaves_an_unverified_account_unverified(client, isolated_app_database, recovery_inbox):
    from core.auth import hash_pwd
    isolated_app_database.users.insert_one({"id": "plain-2", "email": "plain2@example.com", "role": "trainer",
                                            "password_hash": hash_pwd("old-password-1"), "email_verified": False,
                                            "workspace": "private"})
    assert client.post("/api/auth/forgot-password", json={"email": "plain2@example.com"}).status_code == 200
    token = recovery_inbox("plain2@example.com", "/reset-password")
    answer = client.post("/api/auth/reset-password", json={"token": token, "new_password": "a-new-password-2"})
    assert answer.status_code == 200, answer.text
    assert isolated_app_database.users.find_one({"id": "plain-2"})["email_verified"] is False
