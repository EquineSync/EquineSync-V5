"""Founder C47, design row 17 (Q4, C49; lead, 3 Nov 2026). With COMMS_FEATURES=minor_sender_policy on, only a 13 to 17
account holder's own account-security mail still reaches them alone; every other notice copies their guardians.

NOTICE_TEMPLATE_ALLOWLIST only gates callers of resolve_delivery_recipients, so the notices sent straight to an address
that know their recipient (subscription_lifecycle, onboarding_nudge, provider_kyc_notice) go through
minor_communication.notice_addresses. With the switch off everything is as before; an adult keeps the caller's address.
"""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import motor.motor_asyncio
import pytest

from core import minor_communication as mc
from test_minor_delivery_recipient_rules import _capture, _db, _delivered, _resolve, _seed

ON = "minor_sender_policy"
OTHERS = sorted(mc.NOTICE_TEMPLATE_ALLOWLIST - mc.ACCOUNT_SECURITY_TEMPLATES)


def test_the_account_security_templates_are_the_founders_three():
    assert mc.ACCOUNT_SECURITY_TEMPLATES == frozenset({"verify_email", "email_verified_app_download", "password_reset"})
    assert mc.ACCOUNT_SECURITY_TEMPLATES < mc.NOTICE_TEMPLATE_ALLOWLIST


@pytest.mark.parametrize("template", sorted(mc.NOTICE_TEMPLATE_ALLOWLIST))
def test_with_c47_off_a_listed_notice_reaches_a_teen_alone_as_before(monkeypatch, template):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    _capture(monkeypatch)
    assert _delivered(_resolve(_seed(_db()), "email", ["teen-1"], template=template)) == [("teen-1", "recipient")]


@pytest.mark.parametrize("template", sorted(mc.ACCOUNT_SECURITY_TEMPLATES))
def test_with_c47_on_account_security_mail_still_reaches_a_teen_alone(monkeypatch, template):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    _capture(monkeypatch)
    assert _delivered(_resolve(_seed(_db()), "email", ["teen-1"], template=template)) == [("teen-1", "recipient")]


@pytest.mark.parametrize("template", OTHERS)
def test_with_c47_on_every_other_notice_copies_the_guardian(monkeypatch, template):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    _capture(monkeypatch)
    got = _delivered(_resolve(_seed(_db()), "email", ["teen-1"], template=template))
    assert ("teen-1", "recipient") in got and ("aunt-1", "guardian_copy") in got


# ---------------------------------------------------------------- direct senders, real Mongo

BARN = "barn-n17"


def _world(callback, *, c47=True, guardian=True):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_n17_{uuid.uuid4().hex[:8]}"]
        await db.users.insert_many([
            {"id": "teen", "email": "teen@example.com", "full_name": "Tia", "role": "horse_owner", "barn_id": BARN, "account_status": "active",
             "role_status": "active", "birthdate": "2011-05-01", "minor_status": "minor_13_to_17"},
            {"id": "mom", "email": "mom@example.com", "full_name": "Mo", "role": "parent", "barn_id": BARN, "account_status": "active",
             "role_status": "active", "birthdate": "1980-01-01", "minor_status": "adult"},
            {"id": "adult", "email": "adult@example.com", "full_name": "Ada", "role": "horse_owner", "barn_id": BARN, "account_status": "active",
             "role_status": "active", "birthdate": "1980-01-01", "minor_status": "adult"}])
        await db.student_profiles.insert_one({"id": "sp-teen", "barn_id": BARN, "user_id": "teen", "birthdate": "2011-05-01",
                                              "minor_status": "minor_13_to_17"})
        if guardian:
            await db.guardian_links.insert_one({"id": "gl", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "mom",
                                                "status": "active", "version": 1, "authority_scopes": ["COMMUNICATION"]})
            await db.guardian_workflow_consents.insert_one({"id": "c", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "mom",
                                                            "workflow": "messaging", "status": "granted", "version": 1})
        try:
            await callback(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    old = os.environ.get("COMMS_FEATURES")
    os.environ["COMMS_FEATURES"] = ON if c47 else ""
    try:
        asyncio.run(run())
    finally:
        if old is None:
            os.environ.pop("COMMS_FEATURES", None)
        else:
            os.environ["COMMS_FEATURES"] = old


async def _addresses(db, uid, address="given@example.com", template="subscription_lifecycle"):
    got = await mc.notice_addresses(db, user_id=uid, address=address, template=template, source={"kind": "test", "id": "1"}, barn_id=BARN)
    return {"addresses": [d["address"] for d in got["deliveries"]], "held": got["held"]}


def test_notice_addresses_with_c47_off_is_the_callers_address():
    async def check(db):
        assert await _addresses(db, "teen") == {"addresses": ["given@example.com"], "held": None}
    _world(check, c47=False)


def test_notice_addresses_keeps_an_adults_own_address_and_copies_a_minors_guardian():
    async def check(db):
        assert await _addresses(db, "adult") == {"addresses": ["given@example.com"], "held": None}   # not the account's
        assert await _addresses(db, None) == {"addresses": ["given@example.com"], "held": None}      # no known recipient
        got = await _addresses(db, "teen")
        assert sorted(got["addresses"]) == ["mom@example.com", "teen@example.com"] and got["held"] is None
    _world(check)


def test_notice_addresses_holds_a_minors_notice_with_no_guardian():
    async def check(db):
        got = await _addresses(db, "teen")
        assert got["addresses"] == [] and got["held"]
    _world(check, guardian=False)


class _Mail:
    def __init__(self, fails=()):
        self.to, self.fails = [], set(fails)

    async def send(self, **kwargs):
        self.to.append(kwargs["to"])
        return {"status": "error", "error": "refused"} if kwargs["to"] in self.fails else {"status": "sent", "id": "m"}


async def _subscription(db, owner="teen", fails=()):
    from services import subscription_email_dispatcher as sed
    sub = {"stripe_subscription_id": "sub-1", "owner_user_id": owner, "pending_emails": ["payment_failed"], "plan_code": "individual_owner"}
    await db.subscriptions.update_one({"stripe_subscription_id": "sub-1"}, {"$setOnInsert": dict(sub)}, upsert=True)
    mail, stats = _Mail(fails), {"sent": 0, "failed": 0, "permanent_failures": 0}
    await sed._send_one_event(db, {"send": mail.send}, sub, "payment_failed", "http://t", datetime.now(timezone.utc), stats)
    return mail, stats


def test_a_minors_billing_mail_copies_their_guardian_once():
    async def check(db):
        mail, stats = await _subscription(db)
        assert mail.to == ["mom@example.com", "teen@example.com"] and stats["sent"] == 1     # the guardian first
        assert (await db.subscriptions.find_one({"stripe_subscription_id": "sub-1"}))["pending_emails"] == []
    _world(check)


def test_a_minors_billing_mail_with_no_guardian_is_held_not_failed():
    async def check(db):
        mail, stats = await _subscription(db)
        assert mail.to == [] and stats["held"] == 1 and stats["failed"] == 0
        assert (await db.subscription_email_log.find_one({"subscription_id": "sub-1"}))["status"] == "held"
        assert (await db.subscriptions.find_one({"stripe_subscription_id": "sub-1"}))["pending_emails"] == []
    _world(check, guardian=False)


def test_with_c47_off_billing_mail_is_as_before():
    async def check(db):
        mail, _stats = await _subscription(db)
        assert mail.to == ["teen@example.com"]
    _world(check, c47=False)


def test_the_kyc_notice_goes_through_the_rule(monkeypatch):
    from core import provider_kyc
    monkeypatch.setattr(provider_kyc, "external_notifications_enabled", lambda: True)
    sent = []

    async def send(**kwargs):
        sent.append(kwargs["to"])
        return {"status": "sent", "id": "m"}
    monkeypatch.setattr("mailer.send", send)

    async def check(db):
        out = await provider_kyc._email(db, {"id": "teen", "email": "teen@example.com"}, event_type="kyc", subject="s", body="b",
                                        now=datetime.now(timezone.utc))
        assert out == "sent" and sorted(sent) == ["mom@example.com", "teen@example.com"]
    _world(check)


def test_a_held_kyc_notice_says_so(monkeypatch):
    from core import provider_kyc
    monkeypatch.setattr(provider_kyc, "external_notifications_enabled", lambda: True)

    async def send(**_kwargs):
        raise AssertionError("no mail may go")
    monkeypatch.setattr("mailer.send", send)

    async def check(db):
        out = await provider_kyc._email(db, {"id": "teen", "email": "teen@example.com"}, event_type="kyc", subject="s", body="b",
                                        now=datetime.now(timezone.utc))
        assert out == "held"
    _world(check, guardian=False)


# ---------------------------------------------------------------- invites (lead, 3 Nov): no credential in a guardian's mail

def _invite_app(db, sent):
    import httpx
    from fastapi import FastAPI
    from routes import invites

    async def mailer_send(**kwargs):
        sent.append(kwargs)
        return {"status": "sent", "id": "m"}

    async def track(*_a, **_k):
        await asyncio.sleep(0.02)   # as production's analytics write does: the after-response send may run meanwhile
    admin = {"id": "boss", "role": "barn_manager", "barn_id": BARN, "full_name": "Bo Ss"}
    app = FastAPI()
    app.include_router(invites.build_router(
        db=db, get_current_user=lambda: admin, require_setup_role=lambda _u: None, roles=["rider", "horse_owner", "parent"],
        role_labels={"rider": "Rider"}, onboarding_steps=[], mailer_send=mailer_send, track=track,
        base_url_from_request=lambda _r: "http://app.test", create_token=lambda *a, **k: "t", hash_pwd=lambda p: p,
        verify_pwd=lambda *a: True, user_safe=lambda u: u, client_meta=lambda _r: {}, issue_refresh_token=None, jwt_exp_hours=1,
        new_id=lambda: uuid.uuid4().hex, include_public=False), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def _invite(db, email):
    await db.barns.update_one({"id": BARN}, {"$set": {"name": "Sunny Barn"}}, upsert=True)
    sent = []
    async with _invite_app(db, sent) as api:
        made = await api.post("/api/invites", json={"email": email, "role": "rider", "full_name": "Tia Rider"})
    from core import invite_holds
    await invite_holds.drain()   # with C47 on, the send runs after the response
    assert made.status_code in (200, 201), made.text
    return sent


def _holds_no_credential(mail):
    words = " ".join(str(v) for v in mail.values()).lower()
    return not any(needle in words for needle in ("token", "accept-invite", "http://", "https://", "accept_url"))


def test_an_invited_minor_gets_no_link_and_their_guardian_gets_a_link_free_notice():
    """The silent hold (founder 29; lead, 15 Nov 2026): no invitation goes to a minor's address."""
    async def check(db):
        sent = await _invite(db, "teen@example.com")
        assert [m["to"] for m in sent] == ["mom@example.com"]
        notice = sent[0]
        assert "variables" not in notice and notice["subject"] == "Tia was invited to Sunny Barn"
        assert "The invitation was not sent to Tia" in notice["text"] and "joins through a parent or guardian" in notice["text"]
        assert _holds_no_credential(notice)
    _world(check)


def test_the_notice_names_the_child_by_first_name_only():
    async def check(db):
        await db.users.update_one({"id": "teen"}, {"$set": {"full_name": "Tia Marie Rider"}})
        sent = await _invite(db, "teen@example.com")
        notice = next(m for m in sent if m["to"] == "mom@example.com")
        assert "Tia" in notice["text"] and "Marie" not in str(notice) and "Rider" not in str(notice)
    _world(check)


def test_an_under_13_invitee_is_held_too_and_the_notice_never_says_they_can_accept():
    async def check(db):
        await db.users.update_one({"id": "teen"}, {"$set": {"birthdate": "2018-05-01", "minor_status": "under_13"}})
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"birthdate": "2018-05-01", "minor_status": "under_13"}})
        sent = await _invite(db, "teen@example.com")
        assert [m["to"] for m in sent] == ["mom@example.com"]
        assert _holds_no_credential(sent[0]) and "accept" not in sent[0]["text"].lower()
    _world(check)


def test_a_minor_with_no_deliverable_guardian_gets_no_invitation_either():
    """The silent hold replaces the 3 Nov exception: with no one to tell, nothing goes at all."""
    async def check(db):
        sent = await _invite(db, "teen@example.com")
        assert sent == []
        row = await db.invites.find_one({"email": "teen@example.com"})
        assert row["held_for_guardian"] is True and [s["status"] for s in row["sends"]] == ["held_for_guardian"]
    _world(check, guardian=False)


def test_the_rules_doc_says_no_invitation_goes_to_a_minor():
    from pathlib import Path
    rules = (Path(__file__).resolve().parents[2] / "docs" / "MINOR_MESSAGING_RULES.md").read_text(encoding="utf-8")
    assert "no invitation goes to a minor's address, at any age" in rules and "The invite is the one exception" not in rules


@pytest.mark.parametrize("email", ["adult@example.com", "nobody@example.com"])
def test_an_adult_or_an_address_with_no_account_is_invited_as_before(email):
    async def check(db):
        assert [m["to"] for m in await _invite(db, email)] == [email]
    _world(check)


def test_with_c47_off_an_invite_is_as_before():
    async def check(db):
        assert [m["to"] for m in await _invite(db, "teen@example.com")] == ["teen@example.com"]
    _world(check, c47=False)


def test_a_failed_guardian_notice_never_blocks_the_invite():
    async def check(db):
        async def broken(**_kwargs):
            raise RuntimeError("mail down")
        assert await mc.tell_guardians_of_invite(db, email="teen@example.com", barn_name="B", send=broken,
                                                 source={"kind": "invite", "id": "1"}) == 0
    _world(check)


def test_no_mail_that_reaches_a_guardian_carries_a_token_link():
    """Lead, 3 Nov: a guardian copy never carries a credential. Every sender a guardian can be copied on builds its
    links with no token, and only the account holder's own templates use the token-bearing variables."""
    import re
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    copied = ("routes/billing.py", "routes/service_provider_payments.py", "routes/provider_care_reminders.py",
              "routes/provider_client_requests.py", "core/tack_loans.py", "owner_digest.py", "notifications.py", "routes/reports.py",
              "core/provider_kyc.py", "services/subscription_email_dispatcher.py")
    for rel in copied:
        text = (backend / rel).read_text(encoding="utf-8")
        assert not re.search(r"[?&](token|code|otp|key|sig)=", text), rel
    held_by_the_holder = {"onboarding_invite", "password_reset", "verify_email"}
    for path in (backend / "email_templates").rglob("*.html"):
        if re.search(r"\{\{?\s*(accept_url|reset_url|verify_url)", path.read_text(encoding="utf-8")):
            assert any(path.stem.startswith(name) for name in held_by_the_holder), path.name


def test_each_direct_sender_goes_through_the_rule():
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    for rel in ("services/subscription_email_dispatcher.py", "core/provider_kyc.py", "routes/reports.py"):
        text = (backend / rel).read_text(encoding="utf-8")
        assert "notice_addresses(" in text and "send_notice(" in text, rel
    for rel in ("routes/invites.py", "routes/student_guardians.py"):
        assert "tell_guardians_of_invite(" in (backend / rel).read_text(encoding="utf-8"), rel


# ---------------------------------------------------------------- a failed send (review)

def test_nothing_reaches_a_minor_alone_when_their_guardians_copy_fails():
    async def check(db):
        mail, stats = await _subscription(db, fails={"mom@example.com"})
        assert mail.to == ["mom@example.com"] and stats["failed"] == 1 and stats["sent"] == 0      # teen not sent
        row = await db.subscription_email_log.find_one({"subscription_id": "sub-1"})
        assert row["status"] == "failed" and row["last_error"]
        assert (await db.subscriptions.find_one({"stripe_subscription_id": "sub-1"}))["pending_emails"] == ["payment_failed"]
        again, stats = await _subscription(db)                      # the retry reaches both, once
        assert again.to == ["mom@example.com", "teen@example.com"] and stats["sent"] == 1
    _world(check)


def test_a_retry_after_the_minors_copy_failed_does_not_resend_the_guardian():
    async def check(db):
        mail, stats = await _subscription(db, fails={"teen@example.com"})
        assert mail.to == ["mom@example.com", "teen@example.com"] and stats["failed"] == 1
        again, stats = await _subscription(db)
        assert again.to == ["teen@example.com"] and stats["sent"] == 1
    _world(check)


def test_a_later_occurrence_of_the_same_event_reaches_everyone_again():
    async def check(db):
        await _subscription(db)
        await db.subscriptions.update_one({"stripe_subscription_id": "sub-1"}, {"$set": {"pending_emails": ["payment_failed"]}})
        again, _stats = await _subscription(db)
        assert again.to == ["mom@example.com", "teen@example.com"]
    _world(check)


def test_with_c47_off_a_failed_billing_mail_is_a_failure_as_before():
    async def check(db):
        mail, stats = await _subscription(db, fails={"teen@example.com"})
        assert mail.to == ["teen@example.com"] and stats["failed"] == 1
    _world(check, c47=False)


def _kyc(monkeypatch, send):
    from core import provider_kyc
    monkeypatch.setattr(provider_kyc, "external_notifications_enabled", lambda: True)
    monkeypatch.setattr("mailer.send", send)
    return provider_kyc


def test_a_kyc_guardian_copy_with_an_unknown_outcome_stays_unknown_and_stops_the_minors_copy(monkeypatch):
    sent = []

    async def send(**kwargs):
        sent.append(kwargs["to"])
        return {"status": "unknown"}
    provider_kyc = _kyc(monkeypatch, send)

    async def check(db):
        out = await provider_kyc._email(db, {"id": "teen", "email": "teen@example.com"}, event_type="kyc", subject="s", body="b",
                                        now=datetime.now(timezone.utc))
        assert out == "outcome_unknown" and sent == ["mom@example.com"]
    _world(check)


def test_a_raised_kyc_send_is_still_failed(monkeypatch):
    async def send(**_kwargs):
        raise RuntimeError("down")
    provider_kyc = _kyc(monkeypatch, send)

    async def check(db):
        out = await provider_kyc._email(db, {"id": "adult", "email": "adult@example.com"}, event_type="kyc", subject="s", body="b",
                                        now=datetime.now(timezone.utc))
        assert out == "failed"
    _world(check)


class _Silent:
    """A mailer that returns nothing: never an acceptance."""

    def __init__(self):
        self.to = []

    async def send(self, **kwargs):
        self.to.append(kwargs["to"])


async def _silent_subscription(db):
    from services import subscription_email_dispatcher as sed
    sub = {"stripe_subscription_id": "sub-1", "owner_user_id": "teen", "pending_emails": ["payment_failed"], "plan_code": "individual_owner"}
    await db.subscriptions.insert_one(dict(sub))
    mail, stats = _Silent(), {"sent": 0, "failed": 0, "permanent_failures": 0}
    await sed._send_one_event(db, {"send": mail.send}, sub, "payment_failed", "http://t", datetime.now(timezone.utc), stats)
    return mail, stats


@pytest.mark.parametrize("c47", [True, False])
def test_a_mailer_that_returns_nothing_is_a_failure_not_a_success(c47):
    async def check(db):
        mail, stats = await _silent_subscription(db)
        assert stats["sent"] == 0 and stats["failed"] == 1
        assert mail.to == (["mom@example.com"] if c47 else ["teen@example.com"])      # the minor's own copy stopped
        assert (await db.subscriptions.find_one({"stripe_subscription_id": "sub-1"}))["pending_emails"] == ["payment_failed"]
    _world(check, c47=c47)


def test_the_billing_log_keeps_user_ids_and_only_when_there_are_several_recipients():
    async def check(db):
        await _subscription(db, fails={"teen@example.com"})
        row = await db.subscription_email_log.find_one({"subscription_id": "sub-1"})
        assert row["emailed_to"] == ["mom"] and "@" not in str(row["emailed_to"])
    _world(check)


def test_a_single_recipient_send_stores_nothing_new():
    async def check(db):
        await _subscription(db, owner="adult")
        assert "emailed_to" not in await db.subscription_email_log.find_one({"subscription_id": "sub-1"})
    _world(check)


# ---------------------------------------------------------------- founder C77 (lead, 3 Nov): billing mail, no age on file

async def _rider_no_age(db, role="rider"):
    await db.users.insert_one({"id": "noage", "email": "noage@example.com", "full_name": "No Age", "role": role, "barn_id": BARN,
                               "account_status": "active", "role_status": "active"})


def test_billing_mail_reaches_a_holder_with_no_age_on_file_and_no_guardian():
    async def check(db):
        await _rider_no_age(db)
        mail, stats = await _subscription(db, owner="noage")
        assert mail.to == ["noage@example.com"] and stats["sent"] == 1
        rows = await db.audit_log.find({"action": "minor_communication.notice_routed"}, {"_id": 0}).to_list(5)
        assert [r["metadata"] for r in rows] == [{"template": "subscription_lifecycle", "outcome": "account_notice_unknown_age"}]
        assert "noage" not in str(rows)
    _world(check)


@pytest.mark.parametrize("template", ["onboarding_nudge", "provider_kyc_notice"])
def test_c77_is_billing_only_for_direct_mail(template):
    async def check(db):
        await _rider_no_age(db)
        got = await _addresses(db, "noage", template=template)
        assert got["addresses"] == [] and got["held"]
    _world(check)


def test_a_recorded_minor_folded_to_unknown_is_not_let_through():
    async def check(db):
        await _rider_no_age(db)
        await db.users.update_one({"id": "noage"}, {"$set": {"minor_status": "unknown"}})
        await db.student_profiles.insert_one({"id": "sp-n", "barn_id": BARN, "user_id": "noage", "minor_status": "minor_13_to_17"})
        got = await _addresses(db, "noage")
        assert got["addresses"] == [] and got["held"]
    _world(check)


# ---------------------------------------------------------------- the nudge, and the other invite sends

def test_a_guardian_invite_and_a_resent_invite_tell_the_guardians_without_a_link():
    async def check(db):
        await db.barns.update_one({"id": BARN}, {"$set": {"name": "Sunny Barn"}}, upsert=True)
        sent = []
        async with _invite_app(db, sent) as api:
            made = await api.post("/api/invites", json={"email": "teen@example.com", "role": "rider", "full_name": "Tia Rider"})
            from core import invite_holds
            await invite_holds.drain()
            again = await api.post(f"/api/invites/{made.json()['id']}/resend")
            await invite_holds.drain()
        assert again.status_code in (200, 201), again.text
        to_mom = [m for m in sent if m["to"] == "mom@example.com"]
        assert len(to_mom) == 2 and all(_holds_no_credential(m) for m in to_mom)
        assert not [m for m in sent if m["to"] == "teen@example.com"]   # held on create and on resend
    _world(check)


def test_a_guardian_notice_about_equinesync_itself_reads_properly():
    async def check(db):
        sent = []

        async def send(**kwargs):
            sent.append(kwargs)
            return {"status": "sent"}
        assert await mc.tell_guardians_of_invite(db, email="teen@example.com", barn_name="EquineSync", send=send,
                                                 source={"kind": "guardian_invite", "id": "1"}) == 1
        assert "EquineSync on EquineSync" not in sent[0]["text"]
    _world(check)


def test_one_guardians_failed_notice_does_not_stop_the_next():
    async def check(db):
        await db.users.insert_one({"id": "dad", "email": "dad@example.com", "full_name": "Da", "role": "parent", "barn_id": BARN,
                                   "account_status": "active", "role_status": "active", "birthdate": "1980-01-01", "minor_status": "adult"})
        await db.guardian_links.insert_one({"id": "gl2", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "dad",
                                            "status": "active", "version": 1, "authority_scopes": ["COMMUNICATION"]})
        await db.guardian_workflow_consents.insert_one({"id": "c2", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "dad",
                                                        "workflow": "messaging", "status": "granted", "version": 1})
        tried = []

        async def send(**kwargs):
            tried.append(kwargs["to"])
            if len(tried) == 1:
                raise RuntimeError("down")
            return {"status": "sent"}
        assert await mc.tell_guardians_of_invite(db, email="teen@example.com", barn_name="B", send=send,
                                                 source={"kind": "invite", "id": "1"}) == 1
        assert len(tried) == 2
    _world(check)


# ---------------------------------------------------------------- the setup nudge (review)

async def _nudge(db, fails=()):
    from datetime import timedelta
    from routes import reports
    sent = []

    async def mailer_send(**kwargs):
        sent.append(kwargs["to"])
        return {"status": "error", "error": "refused"} if kwargs["to"] in fails else {"status": "sent", "id": "m"}

    async def track(*_a, **_k):
        return None
    stalled = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
    for uid in ("adult", "teen"):
        await db.onboarding_progress.update_one({"user_id": uid, "barn_id": BARN}, {"$setOnInsert": {"updated_at": stalled, "steps": {}}}, upsert=True)
    await db.barns.update_one({"id": BARN}, {"$set": {"name": "Sunny Barn"}}, upsert=True)
    module = reports.build_reports_module(db=db, onboarding_steps=[{"id": "s1", "label": "Start"}], mailer_send=mailer_send, track=track,
                                          base_url_from_request=lambda _r: "http://app.test", require_setup_role=lambda _u: None)
    return await module["send_nudges"](None, "Bo", barn_id=BARN), sent


def test_a_minors_nudge_copies_their_guardian_and_an_adults_is_as_before():
    async def check(db):
        out, sent = await _nudge(db)
        assert sorted(sent) == ["adult@example.com", "mom@example.com", "teen@example.com"] and out["sent"] == 2
    _world(check)


def test_a_nudge_never_reaches_a_minor_alone_when_their_guardians_copy_fails():
    async def check(db):
        out, sent = await _nudge(db, fails={"mom@example.com"})
        assert "teen@example.com" not in sent and out["errors"] == 1
    _world(check)


def test_a_nudge_reaching_only_the_guardian_starts_the_cooldown():
    async def check(db):
        out, _sent = await _nudge(db, fails={"teen@example.com"})
        assert out["errors"] == 1
        row = await db.onboarding_progress.find_one({"user_id": "teen"})
        assert row.get("last_nudged_at")
    _world(check)


def test_one_persons_recipient_failure_does_not_stop_the_nudge_pass(monkeypatch):
    real = mc.notice_addresses

    async def flaky(db, *, user_id, **kwargs):
        if user_id == "teen":
            raise RuntimeError("resolver down")
        return await real(db, user_id=user_id, **kwargs)
    monkeypatch.setattr(mc, "notice_addresses", flaky)

    async def check(db):
        out, sent = await _nudge(db)
        assert sent == ["adult@example.com"] and out["errors"] == 1 and out["sent"] == 1
    _world(check)


def test_a_held_nudge_is_skipped_and_the_adult_still_gets_theirs():
    async def check(db):
        out, sent = await _nudge(db)
        assert sent == ["adult@example.com"] and out["skipped"] == 1
    _world(check, guardian=False)


def test_with_c47_off_a_nudge_is_as_before():
    async def check(db):
        _out, sent = await _nudge(db)
        assert sorted(sent) == ["adult@example.com", "teen@example.com"]
    _world(check, c47=False)
