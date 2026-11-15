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
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect, DuplicateKeyError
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
    assert db.notifications.count_documents({"user_id": "pcl-known"}) == 0   # nothing reached the known owner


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
    """So a refusal, and how long it takes, cannot depend on whether the address has an account. The lookup is marked
    at the users read itself, so moving that read above the spend fails here."""
    db = isolated_app_database
    _world(db)
    events = []
    real_spend = outbound_invites.spend

    async def spend(*args, **kwargs):
        events.append("spend")
        return await real_spend(*args, **kwargs)

    real_find_one = AsyncIOMotorCollection.find_one

    def find_one(self, filter=None, *args, **kwargs):
        if self.name == "users" and isinstance(filter, dict) and filter.get("email") == KNOWN:
            events.append("lookup")
        return real_find_one(self, filter, *args, **kwargs)
    monkeypatch.setattr(outbound_invites, "spend", spend)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
    assert _send(client, KNOWN).status_code == 200
    assert events == ["spend", "lookup"]


def _insert_fails(monkeypatch, error, *, written):
    """The client-request insert raises ``error``, having written the row first when ``written``."""
    real_insert_one = AsyncIOMotorCollection.insert_one

    async def insert_one(self, document, *args, **kwargs):
        if self.name != pcr.COLLECTION:
            return await real_insert_one(self, document, *args, **kwargs)
        if written:
            await real_insert_one(self, document, *args, **kwargs)
        raise error
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", insert_one)


def test_an_insert_that_may_have_written_stays_counted(client, isolated_app_database, monkeypatch):
    """A lost acknowledgement (here the row was written) is not known not to have written, so it is not given back."""
    db = isolated_app_database
    _world(db)
    monkeypatch.setenv("OUTBOUND_INVITE_PROVIDER_CAP", "1")
    with monkeypatch.context() as patch:
        _insert_fails(patch, AutoReconnect("synthetic: written, acknowledgement lost"), written=True)
        with pytest.raises(AutoReconnect):
            _send(client, UNKNOWN)
    assert db.provider_client_requests.count_documents({"owner_email": UNKNOWN}) == 1
    _refused(_send(client, "pcl-second@example.com"), "person")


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

from test_provider_editor_recovery import command, lose_receipt, world  # noqa: E402
from test_private_attachments_custody import scenario  # noqa: E402
from core.provider_editor_commands import command_id  # noqa: E402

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


def test_editor_refuses_the_fourth_request_to_one_address_at_its_check(monkeypatch):
    """The address budget through the editor, as the dashboard sends it: three requests to one address, each cancelled,
    then the fourth is refused before a receipt is claimed."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        form = {"email": "repeat@example.com", "message": ""}
        for n in range(3):
            sent = await command(c, ADAPTER, "create", form, f"repeat-{n}")
            assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text
            cancelled = await c.post(f"/api/service-provider/client-requests/{sent.json()['result']['id']}/cancel", json={})
            assert cancelled.status_code == 200, cancelled.text
        refused = await command(c, ADAPTER, "create", form, "repeat-3")
        assert refused.status_code == 429, refused.text
        detail = refused.json()["detail"]
        assert detail["code"] == "editor_command_rejected"
        assert detail["message"] == ("This address has already been sent 3 invitation emails in the last 24 hours. "
                                     "You can send more later.")
        assert await _receipt(db, actor, "repeat-3") is None
    scenario(run)


@pytest.mark.parametrize("race", ["own_address", "source_changed"])
def test_editor_refused_by_its_rerun_check_reads_as_nothing_saved(monkeypatch, race):
    """The framework's preflight passes; then, before execute re-runs it, the provider's own address changes to the one
    typed, or another of their requests is saved (another tab). The re-run refuses with its fixed words and nothing was
    written, so the receipt reads as refused, not held. (A pending duplicate cannot be reached on the re-run: a new
    pending row changes the source first, which is the second case.)"""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        real_check, calls = outbound_invites.check, []

        async def check_then_race(db_, **kwargs):
            calls.append(kwargs)
            await real_check(db_, **kwargs)
            if len(calls) == 1:
                if race == "own_address":
                    actor["email"] = "typed@example.com"
                else:
                    other = await command(c, ADAPTER, "create", {"email": "other-tab@example.com", "message": ""}, "other-tab")
                    assert other.status_code == 200, other.text
        monkeypatch.setattr(outbound_invites, "check", check_then_race)
        response = await command(c, ADAPTER, "create", {"email": "typed@example.com", "message": ""}, "raced-request")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["state"] == "rejected" and body["rejection_code"] == "module_action_not_applied", body
        assert body["message"] == {"own_address": pcr.OWN_ADDRESS_MESSAGE,
                                   "source_changed": "Provider records changed. Refresh the current source before submitting."}[race]
        assert (await _receipt(db, actor, "raced-request"))["state"] == "rejected"
        assert await db.provider_client_requests.count_documents({"owner_email": "typed@example.com"}) == 0
    scenario(run)


def test_editor_replayed_under_another_barn_writes_its_own_request(monkeypatch):
    """C (lead, 15 Nov 2026): the request's id carries the resolved barn, so the same request id sent again after the
    provider's barn changed is its own request: its own row, its own count, and a receipt that names it."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        first = await command(c, ADAPTER, "create", {"email": "first@example.com", "message": ""}, "replayed")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        actor["barn_id"] = "another-barn"
        again = await command(c, ADAPTER, "create", {"email": "second@example.com", "message": ""}, "replayed")
        assert again.status_code == 200 and again.json()["state"] == "completed", again.text
        assert again.json()["result"]["id"] == command_id(actor, ADAPTER, "replayed") != first.json()["result"]["id"]
        emails = {r["id"]: r["owner_email"] async for r in db.provider_client_requests.find({}, {"_id": 0, "id": 1, "owner_email": 1})}
        assert emails == {first.json()["result"]["id"]: "first@example.com", again.json()["result"]["id"]: "second@example.com"}
        person = await db.outbound_invite_limits.find_one({"_id": "person:" + actor["id"]})
        assert len(person["hits"]) == 2   # each request counted once
        lost = await lose_receipt(c, db, actor, ADAPTER, "create", "replayed")   # barn B's, lost
        assert lost.status_code == 200 and lost.json()["state"] == "completed", lost.text
        assert lost.json()["result"]["id"] == again.json()["result"]["id"]
    scenario(run)


def test_editor_insert_meeting_a_duplicate_key_reads_as_nothing_saved_and_is_given_back(monkeypatch):
    """The id is taken (no longer reachable by a barn replay, since C; kept as the guard): the count is given back
    and the receipt reads as nothing saved, never completing as the row that holds the id."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        monkeypatch.setenv("OUTBOUND_INVITE_PROVIDER_CAP", "1")
        with monkeypatch.context() as patch:
            _insert_fails(patch, DuplicateKeyError("synthetic: the id is taken"), written=False)
            refused = await command(c, ADAPTER, "create", {"email": "taken@example.com", "message": ""}, "taken-id")
        assert refused.status_code == 200, refused.text
        body = refused.json()
        assert body["state"] == "rejected" and body["rejection_code"] == "module_action_not_applied", body
        assert body["message"] == pcr.NOT_WRITTEN_MESSAGE
        read = await c.get(f"/api/editor-commands/{ADAPTER}/create/taken-id")
        assert read.json()["state"] == "rejected"
        assert await db.provider_client_requests.count_documents({}) == 0
        sent = await command(c, ADAPTER, "create", {"email": "next@example.com", "message": ""}, "next-request")
        assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text   # given back
    scenario(run)


def test_editor_receipt_left_pending_under_another_barn_never_completes_as_the_earlier_request(monkeypatch):
    """Round 2 of the review: any barn-B receipt left pending (here the spend fails with an error that is not the
    limit's, so execute stops before the insert) must not reconcile, by the barn-less id, to barn A's row."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        first = await command(c, ADAPTER, "create", {"email": "first@example.com", "message": ""}, "replayed")
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        actor["barn_id"] = "another-barn"

        async def broken(*args, **kwargs):
            raise RuntimeError("synthetic: the counters could not be reached")
        monkeypatch.setattr(outbound_invites, "spend", broken)
        try:
            again = await command(c, ADAPTER, "create", {"email": "second@example.com", "message": ""}, "replayed")
            assert again.status_code >= 500, again.text
        except RuntimeError:
            pass   # the app's exception reaches the test client
        assert (await _receipt(db, actor, "replayed"))["state"] == "pending"
        read = await c.get(f"/api/editor-commands/{ADAPTER}/create/replayed")
        assert read.json().get("state") != "completed", read.text
        assert first.json()["result"]["id"] not in read.text
        assert (await _receipt(db, actor, "replayed"))["state"] == "pending"   # held, not completed
        actor["barn_id"] = "barn"   # barn A's own receipt, its response lost, still reconciles to its own row
        original = await lose_receipt(c, db, actor, ADAPTER, "create", "replayed")
        assert original.status_code == 200 and original.json()["state"] == "completed", original.text
        assert original.json()["result"]["id"] == first.json()["result"]["id"]
    scenario(run)


def test_editor_lost_response_of_a_provider_with_no_barn_reconciles_to_its_own_row(monkeypatch):
    """A provider with no barn id: the receipt key resolves to the primary barn and the row's provider_barn_id is
    None, which the reconcile check reads as the primary barn. A lost response must still complete, or every barn-less
    provider's form would be held for good."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        actor.pop("barn_id", None)
        await db.users.update_one({"id": actor["id"]}, {"$unset": {"barn_id": ""}})
        sent = await command(c, ADAPTER, "create", {"email": "barnless@example.com", "message": ""}, "barnless")
        assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text
        row = await db.provider_client_requests.find_one({"owner_email": "barnless@example.com"})
        assert row["provider_barn_id"] is None
        assert (await _receipt(db, actor, "barnless"))["barn_id"] == "primary"
        recovered = await lose_receipt(c, db, actor, ADAPTER, "create", "barnless")
        assert recovered.status_code == 200 and recovered.json()["state"] == "completed", recovered.text
        assert recovered.json()["result"]["id"] == sent.json()["result"]["id"]
    scenario(run)


@pytest.mark.parametrize("refusal", ["own_address", "plan_ended"])
def test_editor_refused_inside_the_request_before_any_write_reads_as_nothing_saved(monkeypatch, refusal):
    """The re-run preflight passes (its check is the last call before create_request), then create_request's own checks
    refuse: the provider's own address now matches the one typed (422), or the plan that grants client requests ended
    (403). Both come before the mail is counted and before anything is written, so the receipt reads as refused, with
    the refusal's words, never held."""
    async def run(c, db, actor):
        await world(c, db, actor, monkeypatch)
        real_check, calls = outbound_invites.check, []

        async def check_then_change(db_, **kwargs):
            calls.append(kwargs)
            await real_check(db_, **kwargs)
            if len(calls) == 2:   # the re-run's check: create_request runs next
                if refusal == "own_address":
                    actor["email"] = "typed@example.com"
                else:
                    await db.subscriptions.update_many({}, {"$set": {"status": "cancelled"}})
        monkeypatch.setattr(outbound_invites, "check", check_then_change)
        spends = []
        real_spend = outbound_invites.spend

        async def spend(*args, **kwargs):
            spends.append(kwargs["address"])
            return await real_spend(*args, **kwargs)
        monkeypatch.setattr(outbound_invites, "spend", spend)
        response = await command(c, ADAPTER, "create", {"email": "typed@example.com", "message": ""}, "late-refusal")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["state"] == "rejected" and body["rejection_code"] == "module_action_not_applied", body
        if refusal == "own_address":
            assert body["message"] == pcr.OWN_ADDRESS_MESSAGE
        assert len(calls) == 2 and spends == []   # refused inside create_request, before the spend
        assert (await _receipt(db, actor, "late-refusal"))["state"] == "rejected"
        assert await db.provider_client_requests.count_documents({}) == 0
    scenario(run)

