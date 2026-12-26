"""FF-17-R009 follow-up: what a guardian of an adult rider reads and does with their lessons.

Turning 18 changes only the messages between a rider and their trainer. Everything else a guardian does goes on until the
rider has taken over the billing and that guardian pays nothing for them (core/rider_billing). My Lessons, a family's
lesson list, the rider's profile and a family's own cancel all ask core/own_lessons.visible_riders, so each is read here
through its route. When who pays can't be read, the guardian is refused and shown nothing.

Uses the allowance counting tests' app, logins and records (test_ff14_r002_allowance_counting). Real MongoDB and routes."""
from __future__ import annotations

import asyncio
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import bcrypt
import pytest
from pymongo.errors import AutoReconnect, OperationFailure

from test_ff14_r002_allowance_counting import FAMILY_ON, ctx, ok  # noqa: F401  (ctx is that file's fixture)

UNREADABLE = "Your access to this rider could not be checked. Try again."


def guardian(c, name):
    """A parent login of the barn, verified guardian of the rider's profile for lessons and messages."""
    uid, password = f"{c.key}-{name}", secrets.token_urlsafe(24)
    c.db.users.insert_one({"id": uid, "email": uid + "@example.invalid", "full_name": "Synthetic " + name, "role": "parent",
                           "barn_id": c.barn, "minor_status": "adult", "email_verified": True, "account_status": "active",
                           "role_status": "active", "status": "active",
                           "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()})
    c.db.account_memberships.insert_one({"id": uid + "-membership", "user_id": uid, "account_type": "facility",
                                         "account_id": c.barn, "barn_id": c.barn, "role": "parent",
                                         "membership_status": "active", "role_status": "active"})
    c.db.guardian_links.insert_one({"id": uid + "-link", "barn_id": c.barn, "guardian_user_id": uid,
                                    "student_profile_id": c.profile, "status": "active", "consent_status": "granted",
                                    "authority_scopes": ["LESSON_PARTICIPATION", "COMMUNICATION"]})
    response = c.client.post("/api/auth/login", json={"email": uid + "@example.invalid", "password": password})
    assert response.status_code == 200, response.text
    c.headers[name] = {"Authorization": "Bearer " + response.json()["token"], "X-Active-Barn": c.barn}
    return uid


@pytest.fixture
def on(ctx, monkeypatch):
    """The rider is an adult with their own login (role "rider") and two guardians still linked from before 18."""
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", FAMILY_ON + ",practice,rider_programs")
    c.profile = c.key + "-profile"
    c.db.student_profiles.insert_one({"id": c.profile, "barn_id": c.barn, "minor_status": "adult", "status": "active",
                                      "linked_user_id": c.payer})
    # Nobody's account holds the rider: that alone would let its holder read an adult rider.
    c.db.riders.update_one({"id": c.rider}, {"$set": {"student_profile_id": c.profile}, "$unset": {"account_user_id": ""}})
    c.mum, c.dad = guardian(c, "mum"), guardian(c, "dad")
    return c


def pays(c, uid):
    """``uid`` has accepted paying for the rider, by a billing responsibility that is current today."""
    c.db.billing_responsibilities.insert_one({
        "id": f"{uid}-pays", "barn_id": c.barn, "payer_user_id": uid, "rider_id": c.rider, "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


def upcoming(c, days=5):
    return c.lesson((datetime.now(timezone.utc) + timedelta(days=days)).isoformat())


def seen(c, role):
    """What this person reads of the rider: their riders and lessons on My Lessons, the lesson list, and whose lessons
    they may cancel."""
    page, listed = ok(c.call("GET", "/my-lessons", role=role)), ok(c.call("GET", "/lessons", role=role))
    return ([r["id"] for r in page["riders"]], [row["id"] for row in page["lessons"]], [row["id"] for row in listed],
            page["cancellable_rider_ids"])


def cancel(c, lesson, role):
    return c.call("POST", f"/my-lessons/{lesson}/cancel", {"request_id": "cancel-" + uuid4().hex}, role=role)


def test_a_guardian_who_still_pays_keeps_my_lessons_and_one_who_pays_nothing_loses_it_once_the_rider_takes_over(on):
    c = on
    lesson = upcoming(c)
    everything, nothing = ([c.rider], [lesson], [lesson], [c.rider]), ([], [], [], [])
    assert (seen(c, "mum"), seen(c, "dad")) == (everything, everything)  # 18, and the rider has taken over nothing
    pays(c, c.mum)
    assert (seen(c, "mum"), seen(c, "dad")) == (everything, everything)  # a guardian paying isn't the rider taking over
    pays(c, c.payer)  # the rider's own login accepts paying for themselves
    assert seen(c, "mum") == everything
    assert seen(c, "dad") == nothing
    assert seen(c, "rider") == everything


def test_a_guardian_who_still_pays_cancels_an_adult_riders_lesson_and_one_who_stopped_is_refused(on):
    c = on
    before_takeover, after = upcoming(c, 5), upcoming(c, 6)
    done = cancel(c, before_takeover, "dad")
    assert done.status_code == 200, done.text
    assert c.stored(before_takeover)["status"] == "cancelled"
    pays(c, c.mum)
    pays(c, c.payer)  # the rider takes over the billing, and mum still pays part
    unchanged = c.stored(after)
    refused = cancel(c, after, "dad")
    assert (refused.status_code, refused.json().get("detail")) == (404, "Rider not found")
    assert c.stored(after) == unchanged
    done = cancel(c, after, "mum")
    assert done.status_code == 200, done.text
    assert c.stored(after)["status"] == "cancelled"


@pytest.mark.parametrize("path", ["/my-lessons", "/lessons", "/riders/{rider}/profile"])
def test_when_who_pays_cannot_be_read_a_guardian_is_refused_and_shown_nothing(on, monkeypatch, path):
    """Not an empty list, "not found", or a page with a part missing: each would tell a guardian who still has access
    that they have none. A page asks who pays more than once, so each of its reads fails here in turn, alone."""
    from core import rider_billing
    c = on
    upcoming(c)
    path = path.format(rider=c.rider)
    real, asked, failing = rider_billing.accepted_payers, [], []

    async def payers(db, barn_id, student):
        asked.append(student["id"])
        if len(asked) in failing:
            raise AutoReconnect("synthetic outage")
        return await real(db, barn_id, student)
    monkeypatch.setattr(rider_billing, "accepted_payers", payers)
    whole = ok(c.call("GET", path, role="mum"))
    if path.endswith("/profile"):
        assert whole["rider_program"] == {"can_manage": False, "current": None}  # its own check of the family counts too
    reads = len(asked)
    assert reads and set(asked) == {c.profile}
    answers = []
    for nth in range(1, reads + 1):
        asked.clear()
        failing[:] = [nth]
        refused = c.call("GET", path, role="mum")
        answers.append((nth, refused.status_code, refused.json()))
    assert answers == [(nth, 503, {"detail": UNREADABLE}) for nth in range(1, reads + 1)]
    failing[:] = range(1, 100)
    assert c.call("GET", path, role="rider").status_code == 200  # the rider's own access never depends on who pays


@pytest.mark.parametrize("error, raised", [
    (OperationFailure("synthetic conflict", 112, {"errorLabels": ["TransientTransactionError"]}), OperationFailure),
    (AutoReconnect("synthetic outage"), "refused"), (KeyError("beneficiary"), "refused"),
], ids=["transaction_retry", "outage", "malformed_record"])
def test_only_a_transactions_own_retry_error_is_raised_as_it_is(monkeypatch, error, raised):
    from fastapi import HTTPException
    from core import rider_billing

    async def stops(db, barn_id, student, guardian_user_id):
        raise error
    monkeypatch.setattr(rider_billing, "guardian_stops", stops)
    ask = lambda status: rider_billing.guardian_keeps(None, "barn", {"id": "profile", "minor_status": status}, "guardian")
    try:
        got = asyncio.run(ask("adult"))
    except HTTPException as refusal:
        got = ("refused", refusal.status_code, refusal.detail)
    except Exception as other:
        got = type(other)
    assert got == (raised if raised != "refused" else ("refused", 503, UNREADABLE))
    assert asyncio.run(ask("minor_13_to_17")) is True  # a minor's guardian never waits on who pays
