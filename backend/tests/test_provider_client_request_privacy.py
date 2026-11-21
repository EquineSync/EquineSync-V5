"""P2 (lead, 12 Nov 2026, option B): a provider's client request reads the same for every address.

Until the owner answers, the provider must not learn, by body, status or timing, whether the address has an account,
or that account's name or id; a declined request keeps the name hidden too, and the delivery record (mail, held
recipients, delivery policy) never reaches the provider in any state.

The FD-08 fake-DB route harness from tests/test_provider_client_requests.py; synthetic people only.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import pytest

from core import audit_barn_view
from core import provider_client_requests as pcr
from routes import provider_client_requests as route_module
from test_provider_client_requests import PROVIDER, _client, _db_with_premium_provider

REAL_AFTER_RESPONSE = route_module.after_response
CREATE = "/api/service-provider/client-requests"
MINOR = {"id": "minor-1", "email": "minor@example.com", "role": "horse_owner", "full_name": "Mina Minor",
         "barn_id": "barn-1", "minor_status": "minor"}
ADDRESSES = {"known": "owner@example.com", "unknown": "nobody@example.com", "held": "minor@example.com"}
# Fields that differ per request whatever the address is.
PER_REQUEST = {"id", "owner_email", "created_at", "expires_at"}


@pytest.fixture(autouse=True)
def _deliver_inline(monkeypatch):
    async def inline(work):
        await work
    monkeypatch.setattr(route_module, "after_response", inline)

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr(route_module.audit, "record", quiet)
    monkeypatch.setenv("RESEND_API_KEY", "")


def _world():
    db = _db_with_premium_provider()
    db.users.rows.append(dict(MINOR))
    return db


def _row(db, email):
    return next(r for r in db.provider_client_requests.rows if r["owner_email"] == email)


def test_create_answers_the_same_for_a_known_an_unknown_and_a_held_address():
    db = _world()
    provider = _client(db, PROVIDER)
    answers = {kind: provider.post(CREATE, json={"email": email, "message": "Spring visit"})
               for kind, email in ADDRESSES.items()}
    assert {kind: r.status_code for kind, r in answers.items()} == {"known": 200, "unknown": 200, "held": 200}
    bodies = {kind: r.json() for kind, r in answers.items()}
    same = {kind: {k: v for k, v in body.items() if k not in PER_REQUEST} for kind, body in bodies.items()}
    assert same["known"] == same["unknown"] == same["held"], same
    assert set(bodies["known"]) == set(bodies["unknown"]) == set(bodies["held"])
    assert not {"owner_user_id", "owner_name", "awaiting_signup", "mail"} & set(bodies["known"])
    # The three really differ underneath: an account, no account, and a minor whose mail was held.
    assert _row(db, ADDRESSES["known"])["owner_user_id"] == "owner-1"
    assert _row(db, ADDRESSES["unknown"])["awaiting_signup"] is True
    held = _row(db, ADDRESSES["held"])
    assert held["owner_user_id"] == "minor-1" and held["mail"]["held"] == 1 and held["mail"]["deliveries"] == 0
    # The list reads the same way.
    listed = {r["owner_email"]: r for r in provider.get(CREATE).json()}
    rows = [{k: v for k, v in listed[email].items() if k not in PER_REQUEST} for email in ADDRESSES.values()]
    assert rows[0] == rows[1] == rows[2]


def test_the_duplicate_refusal_is_the_same_for_every_address():
    db = _world()
    provider = _client(db, PROVIDER)
    for email in ADDRESSES.values():
        assert provider.post(CREATE, json={"email": email}).status_code == 200
    again = [provider.post(CREATE, json={"email": email.upper()}) for email in ADDRESSES.values()]
    assert [r.status_code for r in again] == [409, 409, 409]
    assert again[0].json() == again[1].json() == again[2].json() == {"detail": pcr.DUPLICATE_MESSAGE}


def test_a_sign_up_after_the_request_changes_nothing_the_provider_reads():
    db = _world()
    provider = _client(db, PROVIDER)
    provider.post(CREATE, json={"email": "nina@example.com"})
    before = provider.get(CREATE).json()
    nina = {"id": "owner-9", "email": "nina@example.com", "full_name": "Nina New", "role": "horse_owner",
            "email_verified": True}
    db.users.rows.append(dict(nina))
    assert asyncio.run(pcr.attach_pending_requests(db, nina)) == 1
    assert _row(db, "nina@example.com")["owner_name"] == "Nina New"   # attached underneath
    assert provider.get(CREATE).json() == before


def test_a_declined_request_keeps_the_name_hidden_and_an_approved_one_shows_it():
    db = _world()
    provider = _client(db, PROVIDER)
    owner = _client(db, next(u for u in db.users.rows if u["id"] == "owner-1"))
    first = provider.post(CREATE, json={"email": "owner@example.com"}).json()
    declined = owner.post(f"/api/me/client-requests/{first['id']}/decline")
    assert declined.status_code == 200, declined.text
    [listed] = provider.get(CREATE).json()
    assert listed["status"] == "declined" and "owner_name" not in listed
    notice = next(n for n in db.notifications.rows if n["event_type"] == "provider_client_request.declined")
    assert "Olive" not in notice["summary"] and "owner@example.com" in notice["summary"]
    second = provider.post(CREATE, json={"email": "owner@example.com"}).json()
    assert owner.post(f"/api/me/client-requests/{second['id']}/approve", json={"horse_ids": ["h1"]}).status_code == 200
    approved = next(r for r in provider.get(CREATE).json() if r["id"] == second["id"])
    assert approved["status"] == "approved" and approved["owner_name"] == "Olive Owner"
    assert not {"owner_user_id", "mail", "grant_ids"} & set(approved)


def test_an_owner_reached_at_a_new_address_is_not_linked_to_the_old_one():
    """The duplicate check keys on the address typed. Keyed on the account, a request to an owner's new address
    was refused while one to their old address was pending, tying the two addresses to one account."""
    db = _world()
    provider = _client(db, PROVIDER)
    assert provider.post(CREATE, json={"email": "owner@example.com"}).status_code == 200
    next(u for u in db.users.rows if u["id"] == "owner-1")["email"] = "olive.new@example.com"
    again = provider.post(CREATE, json={"email": "olive.new@example.com"})
    assert again.status_code == 200, again.text


def test_the_providers_workspace_audit_rows_read_the_same_for_every_address(monkeypatch):
    """What a reader of the provider's own workspace audit log is shown per request, rows and metadata, and what the
    provider's own data export lists, are the same for an adult's account, no account and a minor's; the minor's
    delivery_resolved row is a platform system row."""
    from core import audit as core_audit
    allowed = set(inspect.signature(core_audit.build_entry).parameters)
    rows = []

    async def keep(**kwargs):
        rows.append(core_audit.build_entry(**{k: v for k, v in kwargs.items() if k in allowed}))
    monkeypatch.setattr(core_audit, "record", keep)
    db = _world()
    provider = _client(db, PROVIDER)
    ids = {kind: provider.post(CREATE, json={"email": email}).json()["id"] for kind, email in ADDRESSES.items()}
    office = {"id": "office-1", "role": "admin", "barn_id": PROVIDER["barn_id"]}

    def seen(request_id):
        return sorted((r["action"], json.dumps(audit_barn_view.shown(r, office)["metadata"], sort_keys=True))
                      for r in rows if r["barn_id"] == PROVIDER["barn_id"] and r["resource_id"] == request_id)
    assert seen(ids["known"]) == seen(ids["unknown"]) == seen(ids["held"]) != []
    minor_rows = [r for r in rows if r["resource_id"] == ids["held"]
                  and r["action"] == "minor_communication.delivery_resolved"]
    assert minor_rows and {r["barn_id"] for r in minor_rows} == {core_audit.PLATFORM_AUDIT_BARN_ID}
    assert {r["actor_user_id"] for r in minor_rows} == {None}                   # a system row, not the provider's
    assert {r["metadata"]["sender_user_id"] for r in minor_rows} == {PROVIDER["id"]}   # platform staff still see who

    # The provider's own data export lists their actor rows in their barn and the platform's
    # (core/account_lifecycle.py, audit_log_about_me): the same per request whatever the address.
    def exported(request_id):
        return sorted(r["action"] for r in rows if r["actor_user_id"] == PROVIDER["id"] and r["resource_id"] == request_id
                      and r["barn_id"] in (PROVIDER["barn_id"], core_audit.PLATFORM_AUDIT_BARN_ID))
    assert exported(ids["known"]) == exported(ids["unknown"]) == exported(ids["held"]) != []


def test_cancel_answers_with_the_provider_view():
    db = _world()
    provider = _client(db, PROVIDER)
    created = provider.post(CREATE, json={"email": "owner@example.com"}).json()
    cancelled = provider.post(f"{CREATE}/{created['id']}/cancel").json()
    assert cancelled["status"] == "cancelled" and set(cancelled) <= set(pcr.PROVIDER_FIELDS)


# --- what an audit reader is shown -----------------------------------------------------------------------------------

def test_a_barn_reader_of_the_created_row_does_not_see_the_account_fields():
    row = {"action": "provider_client_request.created", "barn_id": "barn-1",
           "metadata": {"owner_user_id": "owner-1", "awaiting_signup": False, "provider_category": "vet"}}
    barn_reader = {"id": "office-1", "role": "admin", "barn_id": "barn-1"}
    assert audit_barn_view.shown(row, barn_reader)["metadata"] == {"provider_category": "vet"}
    platform = {"id": "ops-1", "role": "admin", "platform_role": "platform_admin"}
    assert audit_barn_view.shown(row, platform) == row
    other = {"action": "provider_client_request.approved", "metadata": {"owner_user_id": "owner-1"}}
    assert audit_barn_view.shown(other, barn_reader) == other


# --- the answer does not wait for the delivery -----------------------------------------------------------------------

def test_the_delivery_runs_after_the_answer(monkeypatch):
    monkeypatch.setattr(route_module, "after_response", REAL_AFTER_RESPONSE)
    db = _world()

    async def run():
        import httpx
        from fastapi import FastAPI

        release = asyncio.Event()
        sent = []

        async def slow_send(address, *args, **kwargs):
            await release.wait()
            sent.append(address)
            return {"status": "sent"}
        monkeypatch.setattr(route_module, "mailer_send", slow_send)

        async def get_current_user():
            return dict(PROVIDER)
        app = FastAPI()
        app.include_router(route_module.build_router(db=db, get_current_user=get_current_user), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            answer = await asyncio.wait_for(client.post(CREATE, json={"email": "nobody@example.com"}), timeout=5)
            assert answer.status_code == 200, answer.text
            assert sent == [] and "mail" not in db.provider_client_requests.rows[0]   # answered before mail went
            release.set()
            await route_module.drain_deliveries()
        assert sent == ["nobody@example.com"]
        assert db.provider_client_requests.rows[0]["mail"]["status"] == "sent"
    asyncio.run(run())
