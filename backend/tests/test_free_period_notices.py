"""PR F: the notice before a free period ends, in app and by email, and the Billing page's words about it
(core/free_period_notices.py, routes/subscriptions.py's GET /subscriptions/me).

The days and words are the lead's, approved on #2136 (7882733336):
- Only the free period's holder, only where the payment gate covers the account, and only while the free period is
  still the workspace's plan (nothing once a paid plan has been chosen).
- 14 days and 3 days before the end. Only the notices still ahead when the end was set are sent: a free period given
  with 10 days left gets the 3-day notice only. A moved end sends again for the new end; an ended one sends none.
- Each notice goes out once per free period, end and kind: a repeated or concurrent pass sends nothing twice.
- In app: "Your free {plan} plan ends on {end}. Choose a plan on the Billing page before then to keep adding and
  changing things." By email: the subject, heading, body and button below, the end written as the set-up email
  writes it, and the body's words for what happens at the end are the payment gate's own.
- The Billing page: while a notice is due, its in-app words; once the gate says the workspace is read-only because
  its free period ended, the gate's own words. Nothing new for an account the gate does not cover.
- Behind FINANCE_FEATURES=free_period: off, nothing is read or sent and the page says nothing new.

Real Mongo. The admin billing router makes the free periods as an administrator does; the subscriptions router
answers the Billing page.
"""
from __future__ import annotations

import asyncio
import importlib
import re
import uuid
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from core import audit
from core.mongo import mongo_client_kwargs
from privileged_session_support import proven_verdict

SUPER = {"id": "sa-1", "role": "admin", "barn_id": "hq", "email": "sa-1@equinesync.test",
         "platform_role": "super_admin", "_privileged_session": proven_verdict()}
WHY = "Pilot trainer, free through the spring"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
END = datetime(2027, 3, 1, 17, 0, tzinfo=timezone.utc)
END_WORDS = "Mar 1, 2027, 5:00 PM UTC"
TRAINER = {"full_name": "Robin Trainer", "email": "robin@trainers.com", "kind": "trainer",
           "plan_tier_code": "trainer_no_lesson", "ends_at": "2027-03-01T17:00:00Z", "reason": WHY}
SET_UP = "/api/admin/billing/free-periods/set-up"
MINUTE = timedelta(minutes=1)


def notices():
    return importlib.import_module("core.free_period_notices")


def plan_name():
    from core.entitlements import plan_by_code
    return plan_by_code("trainer_no_lesson")["name"]


def in_app_words(end_words=END_WORDS):
    return (f"Your free {plan_name()} plan ends on {end_words}. Choose a plan on the Billing page before then to keep "
            "adding and changing things.")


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
    monkeypatch.setenv("PAYWALL_GATE_ROLES", "trainer")       # the gate covers a set-up trainer
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.test")
    for name in ("IDENTITY_FEATURES", "PAYWALL_GATE_DISABLED", "ADMIN_SETUP_LINK_TTL_HOURS", "RENDER_SERVICE_ID",
                 "RECOVERY_FRONTEND_ORIGIN", "RECOVERY_FRONTEND_SERVICE_ID", "PUBLIC_FRONTEND_URL"):
        monkeypatch.delenv(name, raising=False)

    def run(scenario, answer=None):
        clock = Clock(NOW)
        monkeypatch.setattr(importlib.import_module("core.free_periods"), "now", clock)
        # The routes stamp their ledger rows from the real clock; here it follows the pinned one, so "when the end was
        # set" is read on the same clock as the notices.
        monkeypatch.setattr(importlib.import_module("routes.admin_billing_actions"), "_now_iso",
                            lambda: clock().isoformat())
        mail = []

        async def deliver(*, to, subject, template, variables, base="_base", **kwargs):
            mail.append({"to": to, "subject": subject, "template": template, "variables": dict(variables),
                         "html": mailer.render(template, variables, base=base)})
            return answer(mail[-1]) if answer else {"status": "sent", "id": f"msg_{len(mail)}"}
        monkeypatch.setattr(mailer, "send", deliver)

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_free_period_notices_" + uuid.uuid4().hex]
            monkeypatch.setattr(audit, "db", db)
            try:
                from core import tenancy
                await tenancy.ensure_barn_id_index(db)
                from routes.admin_billing_actions import build_router as admin_router
                from routes.subscriptions import build_router as subscriptions_router
                who = {"user": SUPER}

                async def current():
                    return dict(who["user"])
                app = FastAPI()
                app.include_router(admin_router(db=db, get_current_user=current), prefix="/api")
                app.include_router(subscriptions_router(db=db, get_current_user=current), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    api.clock, api.who, api.mail = clock, who, mail
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def set_up(db, api, body=TRAINER):
    api.who["user"] = SUPER
    answer = await api.post(SET_UP, json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()["free_period"]["id"], answer.json()["account"]["id"]


async def notice_mail(api):
    return [m for m in api.mail if m["template"] == notices().TEMPLATE]


async def holder_notifications(db, user_id):
    return await db.notifications.find({"user_id": user_id, "event_type": notices().EVENT_TYPE},
                                       {"_id": 0}).to_list(20)


async def pass_at(db, api, at):
    api.clock.at = at
    return await notices().run_free_period_notice_pass(db)


async def as_holder(db, api, user_id):
    api.who["user"] = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
    answer = await api.get("/api/subscriptions/me")
    assert answer.status_code == 200, answer.text
    return answer.json()


# --- the notices ---------------------------------------------------------------------------------------------------

def test_fourteen_days_before_the_end_the_holder_is_told_in_app_and_by_email_once(on_mongo):
    async def scenario(db, api):
        row_id, user_id = await set_up(db, api)
        await pass_at(db, api, END - timedelta(days=14) - MINUTE)
        assert await notice_mail(api) == [] and await holder_notifications(db, user_id) == []
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        [message] = await notice_mail(api)
        assert message["to"] == "robin@trainers.com"
        assert message["subject"] == f"Your free EquineSync plan ends on {END_WORDS}"
        html = message["html"]
        assert "Free Plan Ending" in html and "Choose a Plan" in html
        assert (f"Hello Robin Trainer, your free {plan_name()} plan ends on {END_WORDS}. To keep adding and changing "
                "things, choose a plan on the Billing page before then. After that date this workspace is read-only "
                "until you choose a plan. Nothing is charged until you do.") in html
        assert 'href="https://app.example.test/billing/subscription"' in html
        [notice] = await holder_notifications(db, user_id)
        assert (notice["title"], notice["summary"], notice["link"], notice["category"]) == (
            "Free Plan Ending", in_app_words(), "/billing/subscription", "billing")
        assert notice["read_at"] is None
        await pass_at(db, api, END - timedelta(days=14) + 2 * MINUTE)
        await pass_at(db, api, END - timedelta(days=4))
        assert len(await notice_mail(api)) == 1 and len(await holder_notifications(db, user_id)) == 1
    on_mongo(scenario)


def test_with_plan_names_on_the_notice_and_the_billing_page_name_the_trainer_plan_by_its_new_name(on_mongo, monkeypatch):
    """PR G: FINANCE_FEATURES=plan_names renames the three trainer plans wherever the app names one, here too."""
    monkeypatch.setenv("FINANCE_FEATURES", "free_period,plan_names")

    async def scenario(db, api):
        row_id, user_id = await set_up(db, api)
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        [message] = await notice_mail(api)
        assert f"Hello Robin Trainer, your free Trainer plan ends on {END_WORDS}." in message["html"]
        assert "Lesson Program" not in message["html"]
        words = (f"Your free Trainer plan ends on {END_WORDS}. Choose a plan on the Billing page before then to keep "
                 "adding and changing things.")
        [notice] = await holder_notifications(db, user_id)
        assert notice["summary"] == words
        assert (await as_holder(db, api, user_id))["free_period_notice"] == {"state": "ending", "message": words}
    on_mongo(scenario)


def test_three_days_before_the_end_the_second_notice_goes_once(on_mongo):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        await pass_at(db, api, END - timedelta(days=3) - MINUTE)
        assert len(await notice_mail(api)) == 1
        await pass_at(db, api, END - timedelta(days=3) + MINUTE)
        await pass_at(db, api, END - timedelta(days=1))
        assert len(await notice_mail(api)) == 2 and len(await holder_notifications(db, user_id)) == 2
        await pass_at(db, api, END + MINUTE)       # past the end: no notice of an end that has passed
        assert len(await notice_mail(api)) == 2
    on_mongo(scenario)


def test_a_free_period_given_with_ten_days_left_gets_only_the_three_day_notice(on_mongo):
    async def scenario(db, api):
        api.clock.at = END - timedelta(days=10)
        _, user_id = await set_up(db, api)
        await pass_at(db, api, END - timedelta(days=10) + timedelta(hours=1))
        await pass_at(db, api, END - timedelta(days=4))
        assert await notice_mail(api) == []
        await pass_at(db, api, END - timedelta(days=3) + MINUTE)
        assert len(await notice_mail(api)) == 1 and len(await holder_notifications(db, user_id)) == 1
    on_mongo(scenario)


def test_a_moved_end_sends_again_for_the_new_end_and_never_for_the_old(on_mongo):
    async def scenario(db, api):
        row_id, user_id = await set_up(db, api)
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        api.who["user"] = SUPER
        moved = await api.post(f"/api/admin/billing/free-periods/{row_id}/end-date",
                               json={"ends_at": "2027-04-01T17:00:00Z", "reason": "The pilot runs a month longer"})
        assert moved.status_code == 200, moved.text
        await pass_at(db, api, END - timedelta(days=3) + MINUTE)        # the old end's 3-day notice: not sent
        assert len(await notice_mail(api)) == 1
        new_end = datetime(2027, 4, 1, 17, 0, tzinfo=timezone.utc)
        await pass_at(db, api, new_end - timedelta(days=14) + MINUTE)
        mails = await notice_mail(api)
        assert len(mails) == 2 and mails[1]["subject"].endswith("Apr 1, 2027, 5:00 PM UTC")
        assert [n["summary"] for n in await holder_notifications(db, user_id)] == [
            in_app_words(), in_app_words("Apr 1, 2027, 5:00 PM UTC")]
    on_mongo(scenario)


def test_a_free_period_ended_now_gets_no_notice(on_mongo):
    async def scenario(db, api):
        row_id, user_id = await set_up(db, api)
        api.clock.at = END - timedelta(days=20)
        api.who["user"] = SUPER
        ended = await api.post(f"/api/admin/billing/free-periods/{row_id}/end", json={"reason": "The pilot finished"})
        assert ended.status_code == 200, ended.text
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        await pass_at(db, api, END - timedelta(days=3) + MINUTE)
        assert await notice_mail(api) == [] and await holder_notifications(db, user_id) == []
    on_mongo(scenario)


def test_an_account_the_gate_does_not_cover_gets_no_notice(on_mongo, monkeypatch):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        monkeypatch.delenv("PAYWALL_GATE_ROLES")      # a trainer is not under the gate: nothing changes at the end
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        await pass_at(db, api, END - timedelta(days=3) + MINUTE)
        assert await notice_mail(api) == [] and await holder_notifications(db, user_id) == []
    on_mongo(scenario)


@pytest.mark.parametrize("how", ["paid_plan_is_the_workspaces", "money_collected"])
def test_once_a_paid_plan_has_been_chosen_no_notice_goes(on_mongo, how):
    async def scenario(db, api):
        row_id, user_id = await set_up(db, api)
        row = await db.subscriptions.find_one({"id": row_id}, {"_id": 0})
        if how == "paid_plan_is_the_workspaces":
            await db.barns.update_one({"id": row["barn_id"]}, {"$set": {"subscription_id": "sub_paid_1"}}, upsert=True)
        else:
            await db.payments.insert_one({"id": "pay_1", "barn_id": row["barn_id"], "status": "succeeded",
                                          "amount_cents": 5999, "subscription_id": "sub_paid_1"})
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        assert await notice_mail(api) == [] and await holder_notifications(db, user_id) == []
    on_mongo(scenario)


def test_with_the_switch_off_nothing_is_sent_or_written(on_mongo, monkeypatch):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        monkeypatch.setenv("FINANCE_FEATURES", "")
        stats = await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        assert stats == {"scanned": 0, "sent": 0, "failed": 0, "held": 0}
        assert await notice_mail(api) == [] and await holder_notifications(db, user_id) == []
        assert await db[notices().COLLECTION].count_documents({}) == 0
    on_mongo(scenario)


def test_a_mail_the_service_did_not_take_is_tried_again_and_the_in_app_notice_is_written_once(on_mongo):
    tries = {"n": 0}

    def answer(message):
        if message["template"] != "free_period_ending":
            return {"status": "sent", "id": "m"}
        tries["n"] += 1
        return {"status": "error"} if tries["n"] == 1 else {"status": "sent", "id": "m2"}

    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        stats = await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        assert stats["failed"] == 1 and stats["sent"] == 0
        stats = await pass_at(db, api, END - timedelta(days=14) + 20 * MINUTE)
        assert stats["sent"] == 1
        await pass_at(db, api, END - timedelta(days=14) + 40 * MINUTE)
        assert len(await notice_mail(api)) == 2 and len(await holder_notifications(db, user_id)) == 1
    on_mongo(scenario, answer=answer)


def test_two_passes_at_once_send_one_notice(on_mongo):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        api.clock.at = END - timedelta(days=14) + MINUTE
        await asyncio.gather(notices().run_free_period_notice_pass(db), notices().run_free_period_notice_pass(db))
        assert len(await notice_mail(api)) == 1 and len(await holder_notifications(db, user_id)) == 1
    on_mongo(scenario)


def test_the_emails_words_for_the_end_are_the_gates_own(on_mongo):
    # The email says what the gate's refusal says (core/paywall_gate.FREE_PERIOD_READ_ONLY_DETAIL), so the two
    # cannot drift: change the gate's words and the email follows, or this test fails.
    from core.paywall_gate import FREE_PERIOD_READ_ONLY_DETAIL
    first, rest = FREE_PERIOD_READ_ONLY_DETAIL.split(". ", 1)
    assert first == "Your free period has ended"
    gate_words = rest[0].lower() + rest[1:]

    async def scenario(db, api):
        await set_up(db, api)
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        [message] = await notice_mail(api)
        text = re.sub(r"\s+", " ", message["html"])
        assert f"After that date {gate_words} Nothing is charged until you do." in text
    on_mongo(scenario)


# --- the Billing page --------------------------------------------------------------------------------------------

def test_the_billing_page_says_the_notice_while_one_is_due(on_mongo):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        api.clock.at = END - timedelta(days=14) - MINUTE
        assert "free_period_notice" not in await as_holder(db, api, user_id)
        api.clock.at = END - timedelta(days=14) + MINUTE
        answer = await as_holder(db, api, user_id)
        assert answer["free_period_notice"] == {"state": "ending", "message": in_app_words()}
    on_mongo(scenario)


def test_the_billing_page_says_the_gates_words_once_the_free_period_has_ended(on_mongo):
    from core.paywall_gate import FREE_PERIOD_READ_ONLY_DETAIL

    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        api.clock.at = END + MINUTE
        answer = await as_holder(db, api, user_id)
        assert answer["free_period_notice"] == {"state": "ended", "message": FREE_PERIOD_READ_ONLY_DETAIL}
    on_mongo(scenario)


@pytest.mark.parametrize("at", [END - timedelta(days=14) + MINUTE, END + MINUTE], ids=["ending", "ended"])
def test_the_billing_page_says_nothing_new_for_an_account_the_gate_does_not_cover(on_mongo, monkeypatch, at):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        monkeypatch.delenv("PAYWALL_GATE_ROLES")
        api.clock.at = at
        assert "free_period_notice" not in await as_holder(db, api, user_id)
    on_mongo(scenario)


@pytest.mark.parametrize("at", [END - timedelta(days=14) + MINUTE, END + MINUTE], ids=["ending", "ended"])
def test_with_the_switch_off_the_billing_page_says_nothing_new(on_mongo, monkeypatch, at):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        monkeypatch.setenv("FINANCE_FEATURES", "")
        api.clock.at = at
        assert "free_period_notice" not in await as_holder(db, api, user_id)
    on_mongo(scenario)


# --- the pure parts ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("set_days_before,now_days_before,expected", [
    (77, 15, None), (77, 14, "days_14"), (77, 4, "days_14"), (77, 3, "days_3"), (77, 0.5, "days_3"),
    (10, 9, None), (10, 3, "days_3"), (2, 1, None), (77, -0.1, None),
], ids=["before_14", "at_14", "between", "at_3", "last_day", "given_10_early", "given_10_at_3", "given_2", "past"])
def test_which_notice_is_due(set_days_before, now_days_before, expected):
    set_at = END - timedelta(days=set_days_before)
    now = END - timedelta(days=now_days_before)
    assert notices().due(END, set_at, now) == expected


def test_the_ending_notice_is_scheduled_by_the_subscription_email_loop():
    # The existing scheduler (the lead, #2136): the notice pass runs in the subscription email loop, under its switch.
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "core" / "lifespan.py").read_text()
    loop = source[source.index("async def _subscription_email_loop"):source.index("asyncio.create_task(_subscription_email_loop())")]
    assert 'audit.job_pass("free_period_notice_pass", run_free_period_notice_pass(db))' in loop


def test_a_row_no_longer_active_is_never_due(on_mongo):
    # The pass reads only active rows; the Billing page asks of the row it shows, so the check is the rule's own.
    async def scenario(db, api):
        row_id, _ = await set_up(db, api)
        row = await db.subscriptions.find_one({"id": row_id}, {"_id": 0})
        at = END - timedelta(days=14) + MINUTE
        assert await notices().notice_due(db, row, at) == "days_14"
        assert await notices().notice_due(db, {**row, "status": "canceled"}, at) is None
    on_mongo(scenario)


def test_a_mail_the_service_never_takes_is_tried_five_times_in_all(on_mongo):
    def answer(message):
        return {"status": "error"} if message["template"] == "free_period_ending" else {"status": "sent", "id": "m"}

    async def scenario(db, api):
        row_id, _ = await set_up(db, api)
        for half_hours in range(12):          # 15, 30, 60 and 120 minutes between tries: about four hours in all
            await pass_at(db, api, END - timedelta(days=14) + MINUTE + half_hours * 30 * MINUTE)
        assert len(await notice_mail(api)) == notices().MAX_ATTEMPTS == 5
        [claim] = await db[notices().COLLECTION].find({}, {"_id": 0}).to_list(5)
        assert (claim["status"], claim["attempts"]) == ("permanent_failure", 5)
    on_mongo(scenario, answer=answer)


# --- a trainer can choose a plan once the free period has ended (the lead on #2136, 20 Dec 2026) ------------------
# A trainer's Billing page is their own account, which offers the plan they chose (plan_awaiting_payment) only when no
# plan row is shown and none was ever had. Once the gate says their own workspace is read-only because its free period
# ended, that plan is offered: the free period no longer counts against it, though it still counts for the trial.

def test_once_the_free_period_has_ended_a_trainer_is_offered_their_plan_with_no_second_trial(on_mongo):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        api.clock.at = END - timedelta(days=1)
        assert (await as_holder(db, api, user_id))["account"]["plan_awaiting_payment"] is None
        api.clock.at = END + MINUTE
        answer = await as_holder(db, api, user_id)
        assert answer["account"]["plan_awaiting_payment"] == "trainer_no_lesson"
        assert answer["account"]["awaiting_trial_days"] == 0       # checkout counts the free period: no trial
        assert "trainer_no_lesson" not in answer["plan_in_force_tiers"]
    on_mongo(scenario)


def test_a_free_period_ended_early_offers_the_trainer_their_plan_too(on_mongo):
    async def scenario(db, api):
        row_id, user_id = await set_up(db, api)
        api.who["user"] = SUPER
        ended = await api.post(f"/api/admin/billing/free-periods/{row_id}/end", json={"reason": "The pilot finished"})
        assert ended.status_code == 200, ended.text
        answer = await as_holder(db, api, user_id)
        assert answer["subscription"] is None and answer["account"]["plan_awaiting_payment"] == "trainer_no_lesson"
    on_mongo(scenario)


@pytest.mark.parametrize("change", ["not_covered", "switch_off"])
def test_without_the_gates_read_only_answer_the_trainer_is_offered_nothing_new(on_mongo, monkeypatch, change):
    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        if change == "not_covered":
            monkeypatch.delenv("PAYWALL_GATE_ROLES")
        else:
            monkeypatch.setenv("FINANCE_FEATURES", "")
        api.clock.at = END + MINUTE
        assert (await as_holder(db, api, user_id))["account"]["plan_awaiting_payment"] is None
    on_mongo(scenario)


# --- the independent review's findings (PR F, round 1) -----------------------------------------------------------

def test_a_pass_that_fails_before_the_mail_is_tried_again(on_mongo, monkeypatch):
    # The claim was left "sending" when anything after it raised, and nothing took it back: the notice was lost.
    from core import minor_communication
    routing = minor_communication.notice_addresses
    calls = {"n": 0}

    async def failing_once(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("the recipient rules could not be read")
        return await routing(*args, **kwargs)
    monkeypatch.setattr(minor_communication, "notice_addresses", failing_once)

    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        stats = await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        assert stats["failed"] == 1 and await notice_mail(api) == []
        await pass_at(db, api, END - timedelta(days=14) + 30 * MINUTE)
        assert len(await notice_mail(api)) == 1 and len(await holder_notifications(db, user_id)) == 1
    on_mongo(scenario)


def test_a_claim_left_sending_by_a_stopped_process_is_taken_back_after_its_lease(on_mongo):
    async def scenario(db, api):
        row_id, user_id = await set_up(db, api)
        at = END - timedelta(days=14) + MINUTE
        row = await db.subscriptions.find_one({"id": row_id}, {"_id": 0})
        key = f"{row_id}|{row['free_period_ends_at']}|days_14"
        await db[notices().COLLECTION].insert_one({
            "_id": key, "subscription_id": row_id, "kind": "days_14", "ends_at": row["free_period_ends_at"],
            "status": "sending", "attempts": 1, "in_app_at": None, "emailed_to": [], "created_at": at.isoformat(),
            "updated_at": at.isoformat()})
        await pass_at(db, api, at + 10 * MINUTE)          # within the lease: another pass may still be sending it
        assert await notice_mail(api) == []
        await pass_at(db, api, at + notices().LEASE + MINUTE)
        assert len(await notice_mail(api)) == 1 and len(await holder_notifications(db, user_id)) == 1
    on_mongo(scenario)


def test_a_notice_is_not_sent_again_when_the_plan_moves_to_the_barn_its_holder_created(on_mongo, monkeypatch):
    # core/barn_plan.settle gives a comped row a new id on the barn (moved_from_row_id keeps the old one).
    monkeypatch.setenv("PAYWALL_GATE_ROLES", "trainer,barn_owner")

    async def scenario(db, api):
        from core.barn_joining import create_own_barn
        row_id, user_id = await set_up(db, api, {**TRAINER, "kind": "facility", "plan_tier_code": "starter_barn",
                                                 "email": "owner@facility.com", "full_name": "Facility Owner"})
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        assert len(await notice_mail(api)) == 1
        holder = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
        await create_own_barn(db, holder, name="New Barn", facility_type="boarding", timezone_name=None)
        moved = await db.subscriptions.find_one({"moved_from_row_id": row_id}, {"_id": 0})
        assert moved and moved["id"] != row_id and moved["barn_id"] != row_id
        await pass_at(db, api, END - timedelta(days=10))
        assert len(await notice_mail(api)) == 1 and len(await holder_notifications(db, user_id)) == 1
        await pass_at(db, api, END - timedelta(days=3) + MINUTE)
        assert len(await notice_mail(api)) == 2
    on_mongo(scenario)


def test_an_end_moved_inside_its_own_window_skips_the_notice_whose_moment_had_passed(on_mongo):
    # When the end was set is read from the ledger: moved ten days before the new end, the 14-day notice's moment had
    # passed when it was set, so only the 3-day notice goes for it.
    async def scenario(db, api):
        row_id, _ = await set_up(db, api)
        new_end = datetime(2027, 6, 1, 17, 0, tzinfo=timezone.utc)
        api.clock.at = new_end - timedelta(days=10)
        api.who["user"] = SUPER
        moved = await api.post(f"/api/admin/billing/free-periods/{row_id}/end-date",
                               json={"ends_at": "2027-06-01T17:00:00Z", "reason": "Reopened for ten more days"})
        assert moved.status_code == 200, moved.text
        await pass_at(db, api, new_end - timedelta(days=10) + MINUTE)
        await pass_at(db, api, new_end - timedelta(days=4))
        assert await notice_mail(api) == []
        await pass_at(db, api, new_end - timedelta(days=3) + MINUTE)
        assert len(await notice_mail(api)) == 1
    on_mongo(scenario)


def test_a_row_changed_while_the_pass_ran_is_read_again_before_its_notice_goes(on_mongo, monkeypatch):
    async def scenario(db, api):
        row_id, _ = await set_up(db, api)
        claim = notices()._claim

        async def end_moved_meanwhile(db_, key, row, kind, now):
            await db.subscriptions.update_one({"id": row_id}, {"$set": {
                "free_period_ends_at": "2027-05-01T17:00:00.000000+00:00",
                "current_period_end": "2027-05-01T17:00:00.000000+00:00"}})
            return await claim(db_, key, row, kind, now)
        monkeypatch.setattr(notices(), "_claim", end_moved_meanwhile)
        await pass_at(db, api, END - timedelta(days=14) + MINUTE)
        assert await notice_mail(api) == []                  # no mail naming the end that was moved
        assert await db[notices().COLLECTION].count_documents({}) == 0
    on_mongo(scenario)


def test_a_mail_the_service_did_not_take_waits_longer_before_each_try(on_mongo):
    def answer(message):
        return {"status": "error"} if message["template"] == "free_period_ending" else {"status": "sent", "id": "m"}

    async def scenario(db, api):
        await set_up(db, api)
        start = END - timedelta(days=14) + MINUTE
        await pass_at(db, api, start)
        await pass_at(db, api, start + 5 * MINUTE)          # too soon after the first try
        assert len(await notice_mail(api)) == 1
        await pass_at(db, api, start + notices().backoff(1) + MINUTE)
        assert len(await notice_mail(api)) == 2
    on_mongo(scenario, answer=answer)


def test_the_billing_page_reads_the_gate_once_and_a_failure_in_it_never_fails_the_page(on_mongo, monkeypatch):
    from core import paywall_gate
    counts = {"has_paid": 0, "refusal": 0}
    has_paid, refusal = paywall_gate.has_paid, paywall_gate.refusal

    async def counted_has_paid(*args, **kwargs):
        counts["has_paid"] += 1
        return await has_paid(*args, **kwargs)

    async def counted_refusal(*args, **kwargs):
        counts["refusal"] += 1
        return await refusal(*args, **kwargs)
    monkeypatch.setattr(paywall_gate, "has_paid", counted_has_paid)
    monkeypatch.setattr(paywall_gate, "refusal", counted_refusal)

    async def scenario(db, api):
        _, user_id = await set_up(db, api)
        api.clock.at = END + MINUTE
        answer = await as_holder(db, api, user_id)
        assert answer["free_period_notice"]["state"] == "ended"
        assert answer["account"]["plan_awaiting_payment"] == "trainer_no_lesson"
        assert counts["has_paid"] <= 1 and counts["refusal"] <= 1, counts

        async def broken(*args, **kwargs):
            raise RuntimeError("a read failed")
        monkeypatch.setattr(notices(), "notice_due", broken)
        api.clock.at = END - timedelta(days=14) + MINUTE
        answer = await as_holder(db, api, user_id)          # answered, without the notice
        assert "free_period_notice" not in answer
    on_mongo(scenario)


def test_the_pass_makes_the_indexes_its_reads_use(on_mongo):
    async def scenario(db, api):
        await set_up(db, api)
        await pass_at(db, api, END - timedelta(days=20))
        subscriptions = await db.subscriptions.index_information()
        ledger = await db.billing_actions.index_information()
        assert any(spec["key"] == [("free_period_ends_at", 1)] for spec in subscriptions.values()), subscriptions
        assert any(spec["key"] == [("subscription_id", 1), ("created_at", -1)] for spec in ledger.values()), ledger
    on_mongo(scenario)


def test_with_the_switch_off_the_loop_does_not_run_the_pass_or_write_its_job_row():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "core" / "lifespan.py").read_text()
    loop = source[source.index("async def _subscription_email_loop"):source.index("asyncio.create_task(_subscription_email_loop())")]
    guarded = loop[loop.index("finance_features.enabled(finance_features.FREE_PERIOD)"):]
    assert 'audit.job_pass("free_period_notice_pass"' in guarded


def test_once_money_was_collected_the_trainer_is_offered_nothing_new_after_the_end(on_mongo):
    # Money collected on the workspace lets it in (paywall_gate.workspace_has_paid): it is not read-only, so neither
    # the gate's words nor the plan are offered.
    async def scenario(db, api):
        row_id, user_id = await set_up(db, api)
        row = await db.subscriptions.find_one({"id": row_id}, {"_id": 0})
        await db.payments.insert_one({"id": "pay_1", "barn_id": row["barn_id"], "status": "succeeded",
                                      "amount_cents": 5999, "subscription_id": "sub_paid_1"})
        api.clock.at = END + MINUTE
        answer = await as_holder(db, api, user_id)
        assert "free_period_notice" not in answer and answer["account"]["plan_awaiting_payment"] is None
    on_mongo(scenario)


def test_a_facilitys_billing_page_says_the_gates_words_once_its_free_period_has_ended(on_mongo, monkeypatch):
    # A facility's holder is the barn's management: the page shows the barn, and the gate's answer is asked for it.
    monkeypatch.setenv("PAYWALL_GATE_ROLES", "trainer,barn_owner")
    from core.paywall_gate import FREE_PERIOD_READ_ONLY_DETAIL

    async def scenario(db, api):
        _, user_id = await set_up(db, api, {**TRAINER, "kind": "facility", "plan_tier_code": "starter_barn",
                                            "email": "owner@facility.com", "full_name": "Facility Owner"})
        api.clock.at = END + MINUTE
        answer = await as_holder(db, api, user_id)
        assert answer["account"] == {"scope": "barn"}
        assert answer["free_period_notice"] == {"state": "ended", "message": FREE_PERIOD_READ_ONLY_DETAIL}
    on_mongo(scenario)


def test_a_claim_left_sending_on_its_last_try_is_not_taken_back(on_mongo):
    # Five tries in all, whichever way they ended: one a stopped process left on its fifth is not tried a sixth time.
    async def scenario(db, api):
        row_id, _ = await set_up(db, api)
        at = END - timedelta(days=14) + MINUTE
        row = await db.subscriptions.find_one({"id": row_id}, {"_id": 0})
        await db[notices().COLLECTION].insert_one({
            "_id": f"{row_id}|{row['free_period_ends_at']}|days_14", "subscription_id": row_id, "kind": "days_14",
            "ends_at": row["free_period_ends_at"], "status": "sending", "attempts": notices().MAX_ATTEMPTS,
            "in_app_at": at.isoformat(), "emailed_to": [], "created_at": at.isoformat(), "updated_at": at.isoformat()})
        await pass_at(db, api, at + notices().LEASE + MINUTE)
        assert await notice_mail(api) == []
    on_mongo(scenario)
