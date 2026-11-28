"""#1761: a delegation given with an offset is live exactly between its real instants.

Every reader that grants compares the stored ``starts_at`` and ``ends_at`` text with the time now in UTC: the session
merge (``core/delegation.active_delegated_capabilities``), training programs (``core/training_programs``), the training
log (``core/training_log_authority``) and lesson cover (``core/lesson_coverage_safety``, tested end to end and on
its own window query in ``test_pc05_coverage_safety.py``). ISO strings in different offsets don't sort as the instants they name, so ``grant``
stores both bounds in UTC, whatever ``IDENTITY_FEATURES=delegation_acceptance`` says.

Each case below is wrong when the offset is kept, because each instant is within the offset's five hours of now:
- a negative offset makes an end still ahead read as passed, and a start still ahead read as passed;
- a positive offset makes an end that has passed read as ahead, and a start that has passed read as ahead.

On real MongoDB, with the acceptance switch off (a delegation is ``active`` at once). The grant and the session merge
run through the real app; the two training readers are called directly."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core.auth import create_token

BARN = "barn_r1761"
TRAINER = ("w_trainer", "trainer")
GROOM = ("w_groom", "groom")
CAP = "training:write"
WEST = timezone(timedelta(hours=-5))
EAST = timezone(timedelta(hours=5))


def _headers(who):
    uid, role = who
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R1761 Barn", "status": "active"})
    for (uid, role), name in ((TRAINER, "Tess Trainer"), (GROOM, "Gus Groom")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})


def _switch_off(monkeypatch):
    tokens = [t.strip() for t in os.environ.get("IDENTITY_FEATURES", "").split(",")
              if t.strip() and t.strip() != "delegation_acceptance"]
    if tokens:
        monkeypatch.setenv("IDENTITY_FEATURES", ",".join(tokens))
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)


def _window(case):
    """(starts_at, ends_at, live now) for a case, as the caller sends them. grant accepts a window whose end has
    already passed (it asks that the end is after the start and within 90 days of it), so no case waits."""
    now = datetime.now(timezone.utc)
    if case == "end ahead, sent in -05:00":
        return (now - timedelta(minutes=1)).isoformat(), (now + timedelta(minutes=30)).astimezone(WEST).isoformat(), True
    if case == "end just passed, sent in +05:00":
        return ((now - timedelta(minutes=10)).isoformat(), (now - timedelta(minutes=1)).astimezone(EAST).isoformat(),
                False)
    if case == "start ahead, sent in -05:00":
        return (now + timedelta(minutes=30)).astimezone(WEST).isoformat(), (now + timedelta(days=1)).isoformat(), False
    if case == "start passed, sent in +05:00":
        return (now - timedelta(minutes=1)).astimezone(EAST).isoformat(), (now + timedelta(days=1)).isoformat(), True
    raise AssertionError(case)


CASES = ["end ahead, sent in -05:00", "end just passed, sent in +05:00", "start ahead, sent in -05:00",
         "start passed, sent in +05:00"]


@pytest.mark.parametrize("case", CASES)
def test_a_delegation_sent_in_another_offset_is_live_exactly_between_its_real_instants(client, isolated_app_database,
                                                                                       monkeypatch, case):
    from core.training_log_authority import _delegators
    from core.training_programs import _delegated_trainers

    db = isolated_app_database
    _seed(db)
    _switch_off(monkeypatch)
    starts_at, ends_at, live = _window(case)
    r = client.post("/api/delegations", headers=_headers(TRAINER),
                    json={"to_user_id": GROOM[0], "capabilities": [CAP], "starts_at": starts_at, "ends_at": ends_at,
                          "reason": "Cover while away"})
    assert r.status_code == 201, r.text
    row = db.delegations.find_one({"id": r.json()["id"]}, {"_id": 0})
    assert row["status"] == "active"
    # Stored in UTC, naming the same instants the caller sent.
    assert row["starts_at"] == datetime.fromisoformat(starts_at).astimezone(timezone.utc).isoformat(), row
    assert row["ends_at"] == datetime.fromisoformat(ends_at).astimezone(timezone.utc).isoformat(), row

    # The session merge.
    listing = client.get("/api/delegations", headers=_headers(GROOM))
    assert listing.status_code == 200, listing.text
    assert listing.json()["active_for_me"] == ([CAP] if live else []), (case, listing.json()["active_for_me"])
    assert {d["id"]: d for d in listing.json()["delegations"]}[row["id"]]["live"] is live, case

    # Training programs and the training log, given a session that names the capability (the merge's own answer is
    # checked above), so each reader's own window is what decides.
    delegate = {"id": GROOM[0], "role": GROOM[1], "barn_id": BARN, "delegated_capabilities": [CAP]}

    async def read():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        try:
            store = motor[db.name]
            return await _delegated_trainers(store, delegate), await _delegators(store, delegate)
        finally:
            motor.close()

    programs, log = asyncio.run(read())
    want = {TRAINER[0]} if live else set()
    assert programs == want and log == want, (case, programs, log)


def test_a_window_at_the_edge_of_the_calendar_is_refused_not_failed(client, isolated_app_database, monkeypatch):
    """A window whose UTC moment falls outside the dates Python can hold (late on 31 December 9999 in a negative
    offset, early on 1 January 0001 in a positive one) is refused with 422, and nothing is stored."""
    db = isolated_app_database
    _seed(db)
    _switch_off(monkeypatch)
    for starts_at, ends_at in (("9999-12-31T20:00:00-05:00", "9999-12-31T22:00:00-05:00"),
                               ("0001-01-01T01:00:00+05:00", "0001-01-02T01:00:00+05:00")):
        r = client.post("/api/delegations", headers=_headers(TRAINER),
                        json={"to_user_id": GROOM[0], "capabilities": [CAP], "starts_at": starts_at, "ends_at": ends_at,
                              "reason": "Cover while away"})
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == "Dates must fall between 0001-01-01 and 9999-12-31 in UTC", r.text
    assert db.delegations.count_documents({}) == 0
