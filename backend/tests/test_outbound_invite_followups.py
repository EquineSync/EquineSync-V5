"""The lead's follow-ups to the invitation mail limit (#1461, 13 Nov 2026).

- A sandbox refusal is definite: the send is given back, as an "error" is, and the guardian copies are still tried.
- The mailer's ambiguity log line carries the provider's status code (a bad key reads differently from a bad address),
  never the provider's message, which can hold the address.
- Every refusal leaves one log line, never with the address; a one-hour window reads "in the last hour".
- A failed write after the send was counted gives it back on create, on the guardian route and on the owner-record
  route; the owner-record route keeps an "unknown" send counted and gives back a refused one.

Real app and Mongo. Rate limits are on for these tests only; nothing is mailed (the provider is replaced).
"""
from __future__ import annotations

import logging

import pytest

from test_outbound_invite_limits import BARN, MANAGER, UNKNOWN, _invite, _refused, _world


@pytest.fixture(autouse=True)
def _limits_on(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    for name in ("OUTBOUND_INVITE_ADDRESS_CAP", "OUTBOUND_INVITE_PERSON_CAP", "OUTBOUND_INVITE_BARN_CAP",
                 "OUTBOUND_INVITE_NEVER_PAID_CAP", "OUTBOUND_INVITE_WINDOW_HOURS", "OUTBOUND_INVITE_PROVIDER_CAP"):
        monkeypatch.delenv(name, raising=False)


def _hits(db, address, actor="manager", barn=BARN):
    from core import outbound_invites as oi
    key = dict(oi._keys({"id": actor}, barn, address))["address"]
    return len(((db.outbound_invite_limits.find_one({"_id": key})) or {}).get("hits") or [])


def _provider(monkeypatch, error):
    import resend
    monkeypatch.setenv("RESEND_API_KEY", "re_test_placeholder")

    def send(_params):
        raise error
    monkeypatch.setattr(resend.Emails, "send", send)


@pytest.mark.parametrize("route", ["create", "resend", "guardian"])
def test_a_sandbox_refusal_is_given_back_and_the_guardians_are_still_told(client, isolated_app_database, monkeypatch,
                                                                          route):
    from resend.exceptions import ResendError
    from core import minor_communication
    db = isolated_app_database
    _world(db, client)
    copies = []

    async def tell(*_a, **kwargs):
        copies.append(kwargs.get("email"))
        return 0
    monkeypatch.setattr(minor_communication, "tell_guardians_of_invite", tell)
    if route == "resend":
        made = _invite(client, UNKNOWN)          # mailed in dev mode first: one hit
        copies.clear()
    _provider(monkeypatch, ResendError(403, "validation_error", "You can only send testing emails to your own address",
                                       "verify a domain"))
    if route == "create":
        response, address = _invite(client, UNKNOWN), UNKNOWN
    elif route == "resend":
        response, address = client.post(f"/api/invites/{made.json()['id']}/resend", headers=MANAGER), UNKNOWN
    else:
        address = "sandboxed-guardian@example.com"
        response = client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                               json={"email": address, "relationship": "parent"})
    assert response.status_code in (200, 201), response.text
    assert response.json()["sends"][-1]["status"] == "sandbox"
    assert _hits(db, address) == (1 if route == "resend" else 0)
    assert copies == [address]


def test_the_ambiguity_log_line_carries_the_provider_status_never_its_message(client, isolated_app_database,
                                                                              monkeypatch, caplog):
    from resend.exceptions import ResendError
    db = isolated_app_database
    _world(db, client)
    _provider(monkeypatch, ResendError(422, "validation_error", f"Invalid `to` field: {UNKNOWN}", "fix the address"))
    with caplog.at_level(logging.WARNING, logger="mailer"):
        assert _invite(client, UNKNOWN).status_code in (200, 201)
    lines = [r.getMessage() for r in caplog.records if "[mailer] send outcome=" in r.getMessage()]
    assert len(lines) == 1 and "outcome=error" in lines[0] and "provider_status=422" in lines[0], lines
    assert UNKNOWN not in caplog.text and "Invalid `to` field" not in caplog.text


def test_every_refusal_is_logged_without_the_address_and_an_hour_window_reads_as_an_hour(client, isolated_app_database,
                                                                                         monkeypatch, caplog):
    db = isolated_app_database
    _world(db, client)
    monkeypatch.setenv("OUTBOUND_INVITE_ADDRESS_CAP", "1")
    monkeypatch.setenv("OUTBOUND_INVITE_WINDOW_HOURS", "1")
    made = _invite(client, UNKNOWN)
    assert made.status_code in (200, 201)
    with caplog.at_level(logging.WARNING):   # a second mail to the same address: the resend reaches the limit
        detail = _refused(client.post(f"/api/invites/{made.json()['id']}/resend", headers=MANAGER), "address")
    assert "in the last hour" in detail["message"] and "hours" not in detail["message"]
    refusals = [r.getMessage() for r in caplog.records if r.getMessage().startswith("outbound_invites: refused")]
    assert len(refusals) == 1, refusals
    assert all(part in refusals[0] for part in ("scope=address", "cap=1", "actor=manager", f"barn={BARN}", "kind="))
    # The limiter's own lines never hold the address. (With no mail key the dev-mode mailer logs the whole message,
    # address included; production always has a key, so that line never runs there.)
    limiter = [r.getMessage() for r in caplog.records if r.name == "core.outbound_invites"]
    assert limiter and not any(UNKNOWN in line for line in limiter)


@pytest.mark.parametrize("failure", ["uncertain", "reserve_409", "duplicate_insert"])
def test_create_gives_the_send_back_only_when_nothing_was_written(client, isolated_app_database, monkeypatch, failure):
    """Lead, 14 Nov 2026: a write that raised may still have written, so it stays counted; reserve's own 409 and an
    insert refused as a duplicate wrote nothing, so the send is given back."""
    from fastapi import HTTPException
    from pymongo.errors import DuplicateKeyError
    from core import invitation_operations
    db = isolated_app_database
    _world(db, client)
    if failure == "uncertain":
        async def broken(*_a, **_k):
            raise RuntimeError("reservation store timed out")
        monkeypatch.setattr(invitation_operations, "reserve", broken)
        with pytest.raises(RuntimeError):
            _invite(client, UNKNOWN)
        assert _hits(db, UNKNOWN) == 1
        return
    if failure == "reserve_409":
        async def refused(*_a, **_k):
            raise HTTPException(409, "An invitation to this address is pending or awaiting a verified outcome.")
        monkeypatch.setattr(invitation_operations, "reserve", refused)
        assert _invite(client, UNKNOWN).status_code == 409
    else:
        async def reserved(*_a, **_k):
            return None
        monkeypatch.setattr(invitation_operations, "reserve", reserved)
        db.invites.create_index("email", unique=True)
        db.invites.insert_one({"id": "inv-already", "email": UNKNOWN, "barn_id": "elsewhere", "status": "pending"})
        with pytest.raises(DuplicateKeyError):
            _invite(client, UNKNOWN)
    assert _hits(db, UNKNOWN) == 0


def test_a_failed_write_after_the_count_gives_the_guardian_invitation_back(client, isolated_app_database):
    """The route's own write fails for real: the store refuses the student's move to guardian_pending."""
    db = isolated_app_database
    _world(db, client)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"status": "draft"}})
    db.command("collMod", "student_profiles", validator={"status": {"$ne": "guardian_pending"}},
               validationLevel="strict", validationAction="error")
    address = "failed-write-guardian@example.com"
    from pymongo.errors import WriteError
    with pytest.raises(WriteError):
        client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                    json={"email": address, "relationship": "parent"})
    assert _hits(db, address) == 0


@pytest.mark.parametrize("failure", ["write", "error", "sandbox", "unknown"])
def test_the_owner_record_route_gives_back_a_failed_write_or_a_refused_send_and_keeps_an_unknown_one(
        client, isolated_app_database, monkeypatch, failure):
    from resend.exceptions import ResendError
    from core import hlc_features, owner_record_links
    from test_owner_record_invitation import _invite as owner_invite, _world as owner_world
    monkeypatch.setenv(hlc_features.ENV_VAR, "owner_invitations,identity_authority")
    db = isolated_app_database
    owner_world(db)
    if failure == "write":
        async def broken(*_a, **_k):
            raise RuntimeError("link store down")
        monkeypatch.setattr(owner_record_links, "create", broken)
    else:
        _provider(monkeypatch, {"error": ResendError(422, "validation_error", "refused", "fix it"),
                                "sandbox": ResendError(403, "validation_error", "testing emails only", "verify a domain"),
                                "unknown": TimeoutError("read timed out")}[failure])
    if failure == "write":
        with pytest.raises(RuntimeError, match="link store down"):
            owner_invite(client)
    else:
        response = owner_invite(client)
    rows = list(db.outbound_invite_limits.find({"_id": {"$regex": "^address:"}}))
    counted = sum(len(r.get("hits") or []) for r in rows)
    if failure == "write":
        assert counted == 0
    else:
        assert response.status_code in (200, 201), response.text
        assert counted == (1 if failure == "unknown" else 0), (failure, counted)


def test_a_reservation_whose_invitation_never_appeared_is_taken_over_once_it_is_stale(client, isolated_app_database):
    """Lead, 14 Nov 2026: reserve() writes the barn-and-address claim naming the new invitation; if the invitation's
    own insert then fails, the claim names an invitation that does not exist, and every later invitation to that
    address answered 409 for good. A claim whose invitation never appeared is now taken over once it is stale (a
    fresh one may still be a write in flight, and keeps its slot)."""
    from datetime import datetime, timedelta, timezone
    from pymongo.errors import WriteError
    db = isolated_app_database
    _world(db, client)
    db.create_collection("invites", validator={"never_written": {"$exists": True}}) if "invites" not in db.list_collection_names() \
        else db.command("collMod", "invites", validator={"never_written": {"$exists": True}})
    with pytest.raises(WriteError):
        _invite(client, UNKNOWN)
    db.command("collMod", "invites", validator={})
    assert db.invites.count_documents({"email": UNKNOWN}) == 0
    assert _invite(client, UNKNOWN).status_code == 409                      # fresh: may still be in flight
    db.invitation_destination_claims.update_many({}, {"$set": {
        "reserved_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()}})
    retried = _invite(client, UNKNOWN)
    assert retried.status_code in (200, 201), retried.text
    assert db.invites.count_documents({"email": UNKNOWN}) == 1


def test_failing_open_is_counted_and_shown_on_the_readiness_read(monkeypatch):
    """Lead, 14 Nov 2026: the limiter fails open on a store fault, but not silently: each time is counted and the
    readiness snapshot (served by /api/health/ready) shows it."""
    import asyncio
    from core import outbound_invites as oi, runtime_state

    class Down:
        def __getitem__(self, _name):
            return self

        async def find_one_and_update(self, *_a, **_k):
            raise RuntimeError("limits collection unreachable")

        async def create_index(self, *_a, **_k):
            return None

    runtime_state.reset_for_tests()
    claim = asyncio.run(oi.spend(Down(), actor={"id": "manager"}, barn_id=BARN, address=UNKNOWN, kind="invite"))
    assert claim.keys == []                                   # nothing was recorded, and the send goes
    degraded = runtime_state.snapshot()["degraded"]["outbound_invite_limits"]
    assert degraded["count"] == 1 and degraded["last_at"]
    runtime_state.reset_for_tests()
