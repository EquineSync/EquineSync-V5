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
    return await mc.notice_addresses(db, user_id=uid, address=address, template=template, source={"kind": "test", "id": "1"}, barn_id=BARN)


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
    def __init__(self):
        self.to = []

    async def send(self, **kwargs):
        self.to.append(kwargs["to"])
        return {"status": "sent", "id": "m"}


async def _subscription(db, owner="teen"):
    from services import subscription_email_dispatcher as sed
    sub = {"stripe_subscription_id": "sub-1", "owner_user_id": owner, "pending_emails": ["payment_failed"], "plan_code": "individual_owner"}
    await db.subscriptions.insert_one(dict(sub))
    mail, stats = _Mail(), {"sent": 0, "failed": 0, "permanent_failures": 0}
    await sed._send_one_event(db, {"send": mail.send}, sub, "payment_failed", "http://t", datetime.now(timezone.utc), stats)
    return mail, stats


def test_a_minors_billing_mail_copies_their_guardian_once():
    async def check(db):
        mail, stats = await _subscription(db)
        assert sorted(mail.to) == ["mom@example.com", "teen@example.com"] and stats["sent"] == 1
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
        return None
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
    assert made.status_code in (200, 201), made.text
    return sent


def _holds_no_credential(mail):
    words = " ".join(str(v) for v in mail.values()).lower()
    return not any(needle in words for needle in ("token", "accept-invite", "http://", "https://", "accept_url"))


def test_an_invited_minor_keeps_the_link_and_their_guardian_gets_a_link_free_notice():
    async def check(db):
        sent = await _invite(db, "teen@example.com")
        by_to = {m["to"]: m for m in sent}
        assert sorted(by_to) == ["mom@example.com", "teen@example.com"]
        assert "accept-invite?token=" in by_to["teen@example.com"]["variables"]["accept_url"]
        notice = by_to["mom@example.com"]
        assert "variables" not in notice and notice["subject"] == "Tia was invited to Sunny Barn"
        assert _holds_no_credential(notice)
    _world(check)


def test_the_notice_names_the_child_by_first_name_only():
    async def check(db):
        await db.users.update_one({"id": "teen"}, {"$set": {"full_name": "Tia Marie Rider"}})
        sent = await _invite(db, "teen@example.com")
        notice = next(m for m in sent if m["to"] == "mom@example.com")
        assert "Tia" in notice["text"] and "Marie" not in str(notice) and "Rider" not in str(notice)
    _world(check)


def test_an_under_13_invitee_keeps_the_link_too():
    async def check(db):
        await db.users.update_one({"id": "teen"}, {"$set": {"birthdate": "2018-05-01", "minor_status": "under_13"}})
        await db.student_profiles.update_one({"id": "sp-teen"}, {"$set": {"birthdate": "2018-05-01", "minor_status": "under_13"}})
        sent = await _invite(db, "teen@example.com")
        assert sorted(m["to"] for m in sent) == ["mom@example.com", "teen@example.com"]
        assert _holds_no_credential(next(m for m in sent if m["to"] == "mom@example.com"))
    _world(check)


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


def test_no_mail_that_reaches_a_guardian_builds_a_token_link():
    """Lead, 3 Nov: a guardian copy never carries a credential. The senders a guardian can be copied on (the chokepoint
    and notice_addresses callers) build no token into their links; a new one here must be looked at."""
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    for rel in ("routes/billing.py", "routes/service_provider_payments.py", "routes/provider_care_reminders.py",
                "routes/provider_client_requests.py", "core/tack_loans.py", "owner_digest.py", "routes/reports.py",
                "core/provider_kyc.py", "services/subscription_email_dispatcher.py"):
        text = (backend / rel).read_text(encoding="utf-8")
        assert "?token=" not in text and "&token=" not in text, rel
