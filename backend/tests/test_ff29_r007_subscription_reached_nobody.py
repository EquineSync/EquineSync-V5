"""FF-29-R007 PR 2: a subscription email that reached nobody is recorded as ``dev_logged`` or ``sandbox``, never as
``sent``.

``mailer.send`` answers ``dev_logged`` when nothing was handed to the provider (no key, or a reserved test address)
and ``sandbox`` when the provider's test mode refused the address. Neither reached anyone. The dispatcher
(services/subscription_email_dispatcher.py) counts only ``sent`` as reaching someone:

- when every copy not yet reached answered ``dev_logged`` or ``sandbox`` and no copy of this email was ever handed to
  the provider, the log row takes that status (``sandbox`` when the answers are mixed), the queued email is removed
  and nothing is retried; it is not a stuck email (lead, Q4: A);
- any copy handed to the provider, on this pass or an earlier one, makes the row ``sent``; ``sent_at`` and
  ``message_id`` name the latest copy handed over, and a row still retrying a minor's own copy carries them while it
  reads ``failed`` (Q8, Q9);
- with the minor sender policy on, a minor's own copy stops when a guardian's copy reached nobody (Q5);
- a re-queued email starts with no old ``sent_at`` or ``message_id``;
- other failures retry as before.

Real MongoDB: each test runs in its own database, named from ``DB_NAME``, and drops it. Every test replaces
``mailer.send`` with a recorder; nothing is handed to a provider and no key is read.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

BARN = "barn-r7"
T1 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
T2 = T1 + timedelta(minutes=15)
T3 = T2 + timedelta(minutes=15)
SANDBOX_REFUSAL = ("You can only send testing emails to your own email address (holder@example.com). "
                   "To send emails to other recipients, please verify a domain")


class _Recorder:
    """Stands in for ``mailer.send``: records each address it is given and answers as the real mailer does for the
    status the case names (``answers`` by address, else ``default``). A send's id is ``<tag>-<call number>``, so each
    pass's sends can be told apart. Nothing reaches a provider."""

    def __init__(self, default="sent", answers=None, tag="msg"):
        self.default, self.answers, self.tag, self.to = default, dict(answers or {}), tag, []

    async def send(self, *, to, subject, template=None, variables=None, html=None, text=None, base="_base"):
        self.to.append(to)
        status = self.answers.get(to, self.default)
        if status == "sent":
            return {"status": "sent", "id": f"{self.tag}-{len(self.to)}", "dev": False}
        if status == "dev_logged":
            return {"status": "dev_logged", "dev": True}
        if status == "sandbox":
            return {"status": "sandbox", "error": SANDBOX_REFUSAL, "dev": True}
        if status == "raise":
            raise RuntimeError("mailer exploded")
        return {"status": "error", "error": "smtp down", "dev": False}


@pytest.fixture
def world(_require_mongo, monkeypatch):
    """``world(check, c47=..., guardians=...)`` seeds an adult account holder, a 13 to 17 account holder ("teen")
    and their guardians in a database of its own, runs ``check(db)`` and drops the database."""
    def run(check, *, c47=False, guardians=("mom",)):
        if c47:
            monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
        else:
            monkeypatch.delenv("COMMS_FEATURES", raising=False)

        async def go():
            client = AsyncIOMotorClient(os.environ["MONGO_URL"])
            db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_r7_{uuid.uuid4().hex[:8]}"]
            people = [
                {"id": "teen", "email": "teen@example.com", "full_name": "Tia", "role": "horse_owner",
                 "birthdate": "2011-05-01", "minor_status": "minor_13_to_17"},
                {"id": "adult", "email": "adult@example.com", "full_name": "Ada", "role": "horse_owner",
                 "birthdate": "1980-01-01", "minor_status": "adult"},
                {"id": "mom", "email": "mom@example.com", "full_name": "Mo", "role": "parent",
                 "birthdate": "1980-01-01", "minor_status": "adult"},
                {"id": "dad", "email": "dad@example.com", "full_name": "Di", "role": "parent",
                 "birthdate": "1979-01-01", "minor_status": "adult"},
            ]
            await db.users.insert_many([{**p, "barn_id": BARN, "account_status": "active", "role_status": "active"}
                                        for p in people])
            await db.student_profiles.insert_one({"id": "sp-teen", "barn_id": BARN, "user_id": "teen",
                                                  "birthdate": "2011-05-01", "minor_status": "minor_13_to_17"})
            for g in guardians:
                await db.guardian_links.insert_one({"id": f"gl-{g}", "barn_id": BARN, "student_profile_id": "sp-teen",
                                                    "guardian_user_id": g, "status": "active", "version": 1,
                                                    "authority_scopes": ["COMMUNICATION"]})
                await db.guardian_workflow_consents.insert_one({"id": f"c-{g}", "barn_id": BARN,
                                                                "student_profile_id": "sp-teen", "guardian_user_id": g,
                                                                "workflow": "messaging", "status": "granted",
                                                                "version": 1})
            try:
                await check(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def _subscription(db, owner, key="payment_failed"):
    sid = f"sub-r7-{owner}"
    await db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "barn_id": BARN, "owner_user_id": owner,
                                       "plan_tier_code": "starter", "billing_cycle": "monthly", "status": "active",
                                       "pending_emails": [key]})
    return sid


async def _pass(db, recorder, now):
    from services.subscription_email_dispatcher import run_subscription_email_pass
    return await run_subscription_email_pass(db, {"send": recorder.send}, public_base_url="http://t", now=now)


async def _row(db, sid, key="payment_failed"):
    return await db.subscription_email_log.find_one({"subscription_id": sid, "event_key": key}, {"_id": 0})


async def _queue(db, sid):
    return (await db.subscriptions.find_one({"stripe_subscription_id": sid}))["pending_emails"]


async def _stuck(db):
    """What "Stuck subscription emails" counts (routes/admin_billing.py, overview and stuck-emails)."""
    from routes.admin_billing import PERMANENT_FAIL_STATUS
    return await db.subscription_email_log.count_documents({"status": PERMANENT_FAIL_STATUS})


# ---------------------------------------------------------------------------------------------------------------------
# Only ``sent`` reaches someone
# ---------------------------------------------------------------------------------------------------------------------

def test_only_a_sent_answer_counts_as_reaching_someone():
    from services import subscription_email_dispatcher as sed
    assert sed.SUCCESS_MAILER_STATUSES == frozenset({"sent"})


@pytest.mark.parametrize("answer", ["dev_logged", "sandbox"])
def test_an_email_that_reached_nobody_is_final_under_its_own_status_and_never_retried(world, answer):
    async def check(db):
        sid = await _subscription(db, "adult")
        recorder = _Recorder(answer)
        stats = await _pass(db, recorder, T1)
        row = await _row(db, sid)
        assert row["status"] == answer                      # main: "sent"
        assert "sent_at" not in row and "message_id" not in row
        assert stats["sent"] == 0 and stats.get(answer) == 1 and stats["failed"] == 0
        assert await _queue(db, sid) == []                  # removed, as for a sent email
        assert await _stuck(db) == 0
        again = await _pass(db, recorder, T2)               # the next pass sends nothing
        assert recorder.to == ["adult@example.com"]
        assert (await _row(db, sid))["status"] == answer and (await _row(db, sid))["attempt"] == 1
        assert again["sent"] == 0 and again["failed"] == 0
    world(check)


def test_a_sandbox_refusal_is_recorded_without_the_providers_words_or_an_address(world):
    async def check(db):
        sid = await _subscription(db, "adult")
        await _pass(db, _Recorder("sandbox"), T1)
        row = await _row(db, sid)
        assert row["status"] == "sandbox"
        assert row["last_error"] and "@" not in row["last_error"] and "verify a domain" not in row["last_error"]
    world(check)


def test_mixed_no_key_and_sandbox_answers_record_sandbox_and_say_so(world, caplog):
    async def check(db):
        sid = await _subscription(db, "teen")
        recorder = _Recorder(answers={"mom@example.com": "dev_logged", "dad@example.com": "sandbox"})
        with caplog.at_level(logging.INFO, logger="equinesync.subscription_emails"):
            stats = await _pass(db, recorder, T1)
        row = await _row(db, sid)
        assert row["status"] == "sandbox"                   # main: "sent"
        assert "sandbox" in row["last_error"] and "dev_logged" in row["last_error"]
        assert sorted(recorder.to) == ["dad@example.com", "mom@example.com"]   # the minor's own copy stopped
        assert stats.get("sandbox") == 1 and stats["sent"] == 0
        assert await _queue(db, sid) == [] and await _stuck(db) == 0
        said = [r.getMessage() for r in caplog.records if r.name == "equinesync.subscription_emails"]
        assert any("reached nobody" in line for line in said) and not any("@" in line for line in said)
    world(check, c47=True, guardians=("mom", "dad"))


def test_a_real_send_is_sent_with_its_message_id_and_time(world):
    """Unchanged from main: a guard, not a red test."""
    async def check(db):
        sid = await _subscription(db, "adult")
        stats = await _pass(db, _Recorder("sent"), T1)
        row = await _row(db, sid)
        assert (row["status"], row["message_id"], row["sent_at"]) == ("sent", "msg-1", T1.isoformat())
        assert stats["sent"] == 1 and await _queue(db, sid) == []
    world(check)


# ---------------------------------------------------------------------------------------------------------------------
# A minor's billing email with the minor sender policy on (C47)
# ---------------------------------------------------------------------------------------------------------------------

def test_with_c47_a_guardian_copy_sent_while_the_minors_copy_fails_reads_failed_with_that_send_then_sent_with_the_latest(world):
    async def check(db):
        sid = await _subscription(db, "teen")
        await _pass(db, _Recorder(answers={"teen@example.com": "error"}), T1)
        row = await _row(db, sid)
        assert row["status"] == "failed" and row["emailed_to"] == ["mom"]
        assert (row.get("sent_at"), row.get("message_id")) == (T1.isoformat(), "msg-1")   # main: (None, None)
        assert await _queue(db, sid) == ["payment_failed"]
        later = _Recorder("sent", tag="later")
        stats = await _pass(db, later, T2)
        row = await _row(db, sid)
        assert later.to == ["teen@example.com"] and stats["sent"] == 1
        assert (row["status"], row["sent_at"], row["message_id"]) == ("sent", T2.isoformat(), "later-1")
        assert await _queue(db, sid) == []
    world(check, c47=True)


@pytest.mark.parametrize("answer", ["dev_logged", "sandbox"])
def test_with_c47_a_guardian_copy_that_reached_nobody_stops_the_minors_own_copy(world, answer):
    async def check(db):
        sid = await _subscription(db, "teen")
        recorder = _Recorder(answers={"mom@example.com": answer})
        stats = await _pass(db, recorder, T1)
        assert recorder.to == ["mom@example.com"]            # main: the minor's own copy went too
        row = await _row(db, sid)
        assert row["status"] == answer and "sent_at" not in row and "message_id" not in row
        assert stats.get(answer) == 1 and stats["sent"] == 0 and stats["failed"] == 0
        assert await _queue(db, sid) == [] and await _stuck(db) == 0
        await _pass(db, recorder, T2)
        assert recorder.to == ["mom@example.com"]            # final: nothing retried
    world(check, c47=True)


def test_with_c47_one_guardian_reached_and_one_reaching_nobody_is_sent_and_the_minors_copy_never_goes(world):
    async def check(db):
        sid = await _subscription(db, "teen")
        recorder = _Recorder(answers={"dad@example.com": "dev_logged"})
        await _pass(db, recorder, T1)
        assert sorted(recorder.to) == ["dad@example.com", "mom@example.com"]   # main: and the minor's own copy
        row = await _row(db, sid)
        mom_id = f"msg-{recorder.to.index('mom@example.com') + 1}"
        assert (row["status"], row["message_id"], row["sent_at"]) == ("sent", mom_id, T1.isoformat())
        assert await _queue(db, sid) == []
    world(check, c47=True, guardians=("mom", "dad"))


def test_with_c47_a_guardian_copy_sent_and_the_minors_own_copy_reaching_nobody_is_sent_with_the_guardians_send(world):
    async def check(db):
        sid = await _subscription(db, "teen")
        await _pass(db, _Recorder(answers={"teen@example.com": "dev_logged"}), T1)
        row = await _row(db, sid)
        assert row["status"] == "sent"
        assert (row.get("message_id"), row.get("sent_at")) == ("msg-1", T1.isoformat())   # main: no message_id
        assert await _queue(db, sid) == []
    world(check, c47=True)


def test_with_c47_a_guardian_copy_sent_on_an_earlier_pass_keeps_the_row_sent_when_the_minors_copy_then_reaches_nobody(world):
    async def check(db):
        sid = await _subscription(db, "teen")
        await _pass(db, _Recorder(answers={"teen@example.com": "error"}), T1)        # mom sent, teen failed
        stats = await _pass(db, _Recorder(answers={"teen@example.com": "sandbox"}, tag="later"), T2)
        row = await _row(db, sid)
        assert row["status"] == "sent" and stats["sent"] == 1
        assert (row.get("message_id"), row.get("sent_at")) == ("msg-1", T1.isoformat())   # main: (None, T2)
        assert await _queue(db, sid) == []
    world(check, c47=True)


def test_with_c47_the_latest_copy_handed_over_on_a_pass_names_the_row(world):
    """Unchanged from main (Q9: keep the latest): a guard. The guardian's copy goes first, the minor's own last."""
    async def check(db):
        sid = await _subscription(db, "teen")
        recorder = _Recorder("sent")
        await _pass(db, recorder, T1)
        row = await _row(db, sid)
        assert recorder.to == ["mom@example.com", "teen@example.com"]
        assert (row["status"], row["message_id"], row["sent_at"]) == ("sent", "msg-2", T1.isoformat())
    world(check, c47=True)


def test_with_c47_an_error_beside_a_copy_that_reached_nobody_still_retries(world):
    """Unchanged from main: a guard. A guardian's ``error`` keeps the email retrying even when the other guardian's
    copy reached nobody."""
    async def check(db):
        sid = await _subscription(db, "teen")
        recorder = _Recorder(answers={"mom@example.com": "error", "dad@example.com": "dev_logged"})
        stats = await _pass(db, recorder, T1)
        row = await _row(db, sid)
        assert (row["status"], row["last_error"]) == ("failed", "smtp down")
        assert "teen@example.com" not in recorder.to and stats["failed"] == 1
        assert await _queue(db, sid) == ["payment_failed"]
    world(check, c47=True, guardians=("mom", "dad"))


# ---------------------------------------------------------------------------------------------------------------------
# A re-queued email, and the failures that retry
# ---------------------------------------------------------------------------------------------------------------------

def test_a_requeued_email_starts_with_no_old_sent_at_or_message_id(world):
    async def check(db):
        sid = await _subscription(db, "adult")
        await _pass(db, _Recorder("sent"), T1)
        await db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$addToSet": {"pending_emails": "payment_failed"}})
        await _pass(db, _Recorder("error"), T2)
        row = await _row(db, sid)
        assert (row["status"], row["attempt"], row["previous_terminal_status"]) == ("failed", 1, "sent")
        assert "sent_at" not in row and "message_id" not in row             # main: T1's sent_at and msg-1
    world(check)


@pytest.mark.parametrize("answer", ["dev_logged", "sandbox"])
def test_a_requeued_email_after_reaching_nobody_starts_a_fresh_count(world, answer):
    async def check(db):
        sid = await _subscription(db, "adult")
        await _pass(db, _Recorder(answer), T1)
        await db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$addToSet": {"pending_emails": "payment_failed"}})
        await _pass(db, _Recorder("sent", tag="later"), T2)
        row = await _row(db, sid)
        assert row.get("previous_terminal_status") == answer                # main: "sent"
        assert (row["status"], row["attempt"], row["message_id"], row["sent_at"]) == ("sent", 1, "later-1", T2.isoformat())
    world(check)


@pytest.mark.parametrize("answer", ["error", "raise"])
def test_an_error_still_retries_and_becomes_a_permanent_failure_at_max_attempts(world, answer):
    """Unchanged from main: a guard."""
    from services.subscription_email_dispatcher import MAX_ATTEMPTS

    async def check(db):
        sid = await _subscription(db, "adult")
        recorder = _Recorder(answer)
        for attempt in range(1, MAX_ATTEMPTS):
            stats = await _pass(db, recorder, T1 + timedelta(minutes=attempt))
            row = await _row(db, sid)
            assert (row["status"], row["attempt"], stats["failed"]) == ("failed", attempt, 1)
            assert await _queue(db, sid) == ["payment_failed"] and await _stuck(db) == 0
        stats = await _pass(db, recorder, T3)
        row = await _row(db, sid)
        assert (row["status"], row["attempt"], stats["permanent_failures"]) == ("permanent_failure", MAX_ATTEMPTS, 1)
        assert await _queue(db, sid) == [] and await _stuck(db) == 1
        assert len(recorder.to) == MAX_ATTEMPTS and "sent_at" not in row
    world(check)
