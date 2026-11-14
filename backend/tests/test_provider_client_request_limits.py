"""R1 (lead, 13 Nov 2026): a provider's client request mails a typed address, so it spends the shared outbound-invite
limit (core/outbound_invites, kind ``provider_client_request``): per provider and address 3, per provider 20, over a
rolling 24 hours, both settings.

The count must not tell the provider anything P2 hides (tests/test_provider_client_request_privacy.py): an address
with an account, one without and a minor's (whose mail is held) are counted and refused alike. A mail is given back
only when nothing was written, never for what the mail did (a minor's mail is held and never tried).

The route runs on the real app and Mongo, with deliveries run inline and the mail key blanked. The editor command
runs on the provider editor harness (tests/test_provider_editor_recovery.py), with the real limit check each time.
Rate limits are switched on for these tests only (the suite runs with ``RATE_LIMIT_ENABLED`` off).
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from core import outbound_invites
from core import provider_client_requests as pcr
from core.auth import create_token
from core.editor_commands import identity
from routes import provider_client_requests as route_module

BARN = "pcl-limit-barn"
VET = "pcl-limit-vet"
CREATE = "/api/service-provider/client-requests"
KNOWN, UNKNOWN, HELD = "pcl-known@example.com", "pcl-nobody@example.com", "pcl-minor@example.com"
WORDS_PERSON_20 = "You've sent 20 invitation emails in the last 24 hours. You can send more later."


@pytest.fixture(autouse=True)
def _limits_on(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    for name in ("OUTBOUND_INVITE_ADDRESS_CAP", "OUTBOUND_INVITE_PERSON_CAP", "OUTBOUND_INVITE_BARN_CAP",
                 "OUTBOUND_INVITE_NEVER_PAID_CAP", "OUTBOUND_INVITE_WINDOW_HOURS", "OUTBOUND_INVITE_PROVIDER_CAP"):
        monkeypatch.delenv(name, raising=False)

    async def inline(work):
        await work
    monkeypatch.setattr(route_module, "after_response", inline)


def _vet():
    return {"Authorization": "Bearer " + create_token(VET, "veterinarian", BARN), "X-Active-Barn": BARN}


def _world(db):
    db.barns.insert_one({"id": BARN, "name": "Synthetic barn", "status": "active"})
    people = [(VET, "veterinarian", VET + "@example.com", {}),
              ("pcl-known", "horse_owner", KNOWN, {"minor_status": "adult"}),
              ("pcl-minor", "horse_owner", HELD, {"minor_status": "minor_13_to_17"})]
    for uid, role, email, extra in people:
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(), "email": email,
                             "email_verified": True, "account_status": "active", "role_status": "active", **extra})
        db.account_memberships.insert_one({"id": f"member-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.subscriptions.insert_one({"id": "pcl-limit-sub", "owner_user_id": VET,
                                 "plan_tier_code": "service_provider_premium", "status": "active"})


def _send(client, email):
    return client.post(CREATE, headers=_vet(), json={"email": email, "message": "Spring visit"})


def _cancel(client, request_id):
    response = client.post(f"{CREATE}/{request_id}/cancel", headers=_vet(), json={})
    assert response.status_code == 200, response.text


def _refused(response, scope):
    assert response.status_code == 429, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "invitation_mail_limit" and detail["scope"] == scope
    assert int(response.headers["Retry-After"]) == detail["retry_after_seconds"]
    return detail


def _same(a, b):
    """Two refusals moments apart: everything equal but the wait, which may differ by a second or so."""
    assert {k: v for k, v in a.items() if k != "retry_after_seconds"} == {k: v for k, v in b.items() if k != "retry_after_seconds"}
    assert abs(a["retry_after_seconds"] - b["retry_after_seconds"]) <= 60


def test_a_provider_sends_twenty_requests_a_day_counted_over_every_address(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    for n in range(20):
        sent = _send(client, f"pcl-client-{n}@example.com")
        assert sent.status_code == 200, (n, sent.text)
    refused = _refused(_send(client, "pcl-client-20@example.com"), "person")
    assert refused["message"] == WORDS_PERSON_20
    assert db.provider_client_requests.count_documents({}) == 20   # the refused one wrote nothing


def test_a_known_an_unknown_and_a_held_address_are_refused_alike(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    monkeypatch.setenv("OUTBOUND_INVITE_PROVIDER_CAP", "1")
    assert _send(client, "pcl-first@example.com").status_code == 200
    answers = [_refused(_send(client, email), "person") for email in (KNOWN, UNKNOWN, HELD)]
    _same(answers[0], answers[1])
    _same(answers[0], answers[2])
    assert answers[0]["message"].startswith("You've sent 1 invitation email in the last 24 hours.")
    assert db.provider_client_requests.count_documents({"owner_email": {"$in": [KNOWN, UNKNOWN, HELD]}}) == 0
    # Nothing reached the known owner either: the refusal comes before the address is looked up.
    assert db.notifications.count_documents({"user_id": "pcl-known"}) == 0


def test_each_address_gets_three_requests_a_day_whether_or_not_it_has_an_account_or_its_mail_is_held(
        client, isolated_app_database):
    """Cancel and send again is counted on the address. A minor's request mails no one (held), but it is counted the
    same as the others, or the fourth answer would tell the provider which address was a minor's."""
    db = isolated_app_database
    _world(db)
    for email in (KNOWN, UNKNOWN, HELD):
        for _ in range(3):
            sent = _send(client, email)
            assert sent.status_code == 200, sent.text
            _cancel(client, sent.json()["id"])
    held = db.provider_client_requests.find_one({"owner_email": HELD})
    assert held["mail"]["held"] == 1 and held["mail"]["deliveries"] == 0   # really held: no mail went
    answers = [_refused(_send(client, email), "address") for email in (KNOWN, UNKNOWN, HELD)]
    _same(answers[0], answers[1])
    _same(answers[0], answers[2])
    assert db.provider_client_requests.count_documents({}) == 9


@pytest.mark.parametrize("outcome", ["error", "unknown", "sent"])
def test_a_request_stays_counted_whatever_its_mail_does_for_every_address(client, isolated_app_database, monkeypatch,
                                                                          outcome):
    """Independent review, 13 Nov 2026: giving back a mail the provider refused would count a known or unknown address
    differently from a minor's, whose mail is held and never tried, whenever the mail provider refuses (its own rate
    limit, a bad key). The request row is written whatever the mail does, so it stays counted, for every address."""
    db = isolated_app_database
    _world(db)
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")
    mail = AsyncMock(return_value={"status": outcome})
    monkeypatch.setattr(route_module, "mailer_send", mail)
    for email in (KNOWN, UNKNOWN, HELD):
        sent = _send(client, email)
        assert sent.status_code == 200, sent.text
        _cancel(client, sent.json()["id"])
    assert mail.await_count == 2   # the known owner and the unknown address; the minor's mail was held
    assert all(call.kwargs.get("preserve_ambiguity") is True for call in mail.await_args_list)
    assert db.provider_client_requests.find_one({"owner_email": UNKNOWN})["mail"]["status"] == outcome
    answers = [_refused(_send(client, email), "address") for email in (KNOWN, UNKNOWN, HELD)]
    _same(answers[0], answers[1])
    _same(answers[0], answers[2])


def test_the_limit_is_spent_before_the_address_is_looked_up(client, isolated_app_database, monkeypatch):
    """So a refusal, and how long it takes, cannot depend on whether the address has an account."""
    db = isolated_app_database
    _world(db)
    events = []
    real_spend = outbound_invites.spend

    async def spend(*args, **kwargs):
        events.append("spend")
        return await real_spend(*args, **kwargs)

    from core import config
    real_proven = config.inbox_proven

    def proven(user):
        events.append("lookup")
        return real_proven(user)
    monkeypatch.setattr(outbound_invites, "spend", spend)
    monkeypatch.setattr(config, "inbox_proven", proven)
    assert _send(client, KNOWN).status_code == 200
    assert events == ["spend", "lookup"]


def test_a_request_that_fails_before_it_is_written_is_given_back(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    monkeypatch.setenv("OUTBOUND_INVITE_PROVIDER_CAP", "1")

    def broken(**kwargs):
        raise RuntimeError("synthetic failure before the write")
    with monkeypatch.context() as patch:
        patch.setattr(pcr, "new_request", broken)
        with pytest.raises(RuntimeError):
            _send(client, UNKNOWN)
    assert db.provider_client_requests.count_documents({}) == 0
    assert _send(client, UNKNOWN).status_code == 200   # the failed one was not counted


# ---- the editor command (the screen's only way to send) -------------------------------------------------------------

from test_provider_editor_recovery import command, world  # noqa: E402
from test_private_attachments_custody import scenario  # noqa: E402

ADAPTER = "provider_client_editor"


def _receipt(db, actor, request):
    return db.registered_editor_command_receipts.find_one(identity(actor, ADAPTER, "create", request))


def test_editor_refused_at_its_check_claims_no_receipt(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        monkeypatch.setenv("OUTBOUND_INVITE_PROVIDER_CAP", "1")
        assert (await command(c, ADAPTER, "create", {"email": "first@example.com"}, "first-request")).status_code == 200
        refused = await command(c, ADAPTER, "create", {"email": "second@example.com"}, "second-request")
        assert refused.status_code == 429, refused.text
        detail = refused.json()["detail"]
        assert detail["code"] == "editor_command_rejected" and detail["message"].endswith(" You can send more later.")
        assert int(refused.headers["Retry-After"]) == detail["retry_after_seconds"] > 0
        assert await _receipt(db, actor, "second-request") is None
        assert await db.provider_client_requests.count_documents({}) == 1
    scenario(run)


@pytest.mark.parametrize("spent_after_call", [1, 2])
def test_editor_refused_after_its_check_passed_reads_as_nothing_saved(monkeypatch, spent_after_call):
    """The real check passes at the framework's preflight (call 1), then another send spends the last of the budget.
    Spent after call 1, execute's re-run of the preflight refuses (call 2); spent after call 2, that re-run passes and
    create_request's spend refuses. Either way nothing was written, so the receipt is rejected with the limit's words
    (never held), and no mail goes."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        monkeypatch.setenv("OUTBOUND_INVITE_PROVIDER_CAP", "1")
        real_check, calls = outbound_invites.check, []

        async def check_then_spend(db_, **kwargs):
            calls.append(kwargs)
            await real_check(db_, **kwargs)
            if len(calls) == spent_after_call:   # another send takes the last of the provider's budget
                await outbound_invites.spend(db_, actor=kwargs["actor"], barn_id=None, address="other@example.com",
                                             kind="provider_client_request")
        monkeypatch.setattr(outbound_invites, "check", check_then_spend)
        response = await command(c, ADAPTER, "create", {"email": "late@example.com"}, "late-request")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["state"] == "rejected" and body["rejection_code"] == "module_action_not_applied"
        assert body["requires_source_review"] is True
        assert body["message"] == "You've sent 1 invitation email in the last 24 hours. You can send more later."
        assert len(calls) == 2 and all(k["kind"] == "provider_client_request" and k["barn_id"] is None for k in calls)
        stored = await _receipt(db, actor, "late-request")
        assert stored["state"] == "rejected" and stored["no_effect_proof"]["effect"] == "not_recorded"
        assert await db.provider_client_requests.count_documents({}) == 0
        assert route_module.mailer_send.await_count == 0
        # Read again, the receipt still says nothing was saved.
        again = await c.get(f"/api/editor-commands/{ADAPTER}/create/late-request")
        assert again.status_code == 200 and again.json()["rejection_code"] == "module_action_not_applied"
    scenario(run)


def test_editor_send_spends_once(monkeypatch):
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        response = await command(c, ADAPTER, "create", {"email": "owner-to-be@example.com"}, "one-request")
        assert response.status_code == 200 and response.json()["state"] == "completed", response.text
        counters = {row["_id"].split(":")[0]: len(row["hits"]) async for row in db.outbound_invite_limits.find()}
        assert counters == {"address": 1, "person": 1}   # no barn: per provider and address, and per provider
    scenario(run)
