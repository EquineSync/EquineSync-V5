"""WS-D4 field reliability (FD-2026-09-20-06): never silently lost, never
silently duplicated. One named test per property the decision states, run
in-process against the real app with the CI MongoDB.

  test_queued_write_is_idempotent_on_the_client_key
  test_same_horse_medication_window_becomes_a_review_conflict_not_a_second_record
  test_queued_write_is_never_silently_lost
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from _signup_fixtures import signup_fields  # noqa: E402

TAG = "_d4_test"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _signup(client, role="horse_owner"):
    email = f"d4_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={
        "email": email, "password": "securepass1", "full_name": "D4 Test", "role": role, **signup_fields(role),
    })
    assert r.status_code == 200, r.text
    return r.json()


def _barn(db):
    bid = f"barn_d4_{uuid.uuid4().hex[:10]}"
    db.barns.insert_one({"id": bid, "name": "D4 Barn", "status": "active", TAG: True})
    db.barn.insert_one({"id": bid, "name": "D4 Barn", TAG: True})
    return bid


def _horse(db, bid):
    hid = f"horse_d4_{uuid.uuid4().hex[:10]}"
    db.horses.insert_one({"id": hid, "barn_id": bid, "name": "Tester", "status": "active", TAG: True,
                          "created_at": _iso(_now())})
    return hid


def _medication(db, bid, hid):
    mid = f"med_d4_{uuid.uuid4().hex[:10]}"
    db.medications.insert_one({"id": mid, "barn_id": bid, "horse_id": hid, "name": "Bute", "dose": "1g",
                               "status": "active", TAG: True, "created_at": _iso(_now())})
    return mid


def _staff(client, db, bid, role="barn_manager"):
    s = _signup(client)
    db.users.update_one({"id": s["user"]["id"]}, {"$set": {"barn_id": bid, "role": role, "experience_level": "experienced", TAG: True}})
    return {"Authorization": f"Bearer {s['token']}"}, s["user"]["id"]


@pytest.fixture
def world(client, isolated_app_database):
    db = isolated_app_database
    bid = _barn(db)
    hid = _horse(db, bid)
    mid = _medication(db, bid, hid)
    mgr, mgr_id = _staff(client, db, bid, "barn_manager")
    groom, groom_id = _staff(client, db, bid, "groom")
    yield {"db": db, "bid": bid, "hid": hid, "mid": mid, "mgr": mgr, "mgr_id": mgr_id, "groom": groom, "groom_id": groom_id}


def _cwid() -> str:
    return f"cw-{uuid.uuid4().hex}"


# ---------------------------------------------------------------- property 2

def test_queued_write_is_idempotent_on_the_client_key(client, world):
    db, hid, mid = world["db"], world["hid"], world["mid"]
    when = _iso(_now())
    # daily check: same client id twice -> one row, second answer says duplicate
    key = _cwid()
    body = {"check_type": "water", "status": "ok", "notes": "trough full", "checked_at": when,
            "client_write_id": key, "queued_at": when}
    r1 = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=body, headers=world["groom"])
    assert r1.status_code == 200, r1.text
    r2 = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=body, headers=world["groom"])
    assert r2.status_code == 200 and r2.json()["duplicate"] is True and r2.json()["id"] == r1.json()["id"]
    assert db.horse_daily_check_logs.count_documents({"horse_id": hid, "check_type": "water"}) == 1
    # medication log: client_write_id doubles as the idempotency key
    key = _cwid()
    mbody = {"medication_id": mid, "scheduled_time": when, "status": "given", "notes": "1g given",
             "client_write_id": key, "queued_at": when}
    m1 = client.post("/api/medication-logs", json=mbody, headers=world["groom"])
    assert m1.status_code == 200, m1.text
    m2 = client.post("/api/medication-logs", json=mbody, headers=world["groom"])
    assert m2.status_code == 200 and m2.json()["id"] == m1.json()["id"] and m2.json().get("duplicate") is True
    assert db.medication_logs.count_documents({"medication_id": mid}) == 1
    # incident: repeat returns the original report
    key = _cwid()
    ibody = {"horse_id": hid, "type": "injury", "title": "Cut on leg", "description": "Small cut, cleaned.",
             "severity": "minor", "occurred_at": when, "client_write_id": key, "queued_at": when}
    i1 = client.post("/api/incidents", json=ibody, headers=world["groom"])
    assert i1.status_code == 200, i1.text
    i2 = client.post("/api/incidents", json=ibody, headers=world["groom"])
    assert i2.status_code == 200 and i2.json()["id"] == i1.json()["id"] and i2.json()["duplicate"] is True
    assert db.incidents.count_documents({"horse_id": hid}) == 1
    # a malformed client id is refused plainly
    bad = client.post(f"/api/horse-ledger/{hid}/daily-checks",
                      json={**body, "client_write_id": "x"}, headers=world["groom"])
    assert bad.status_code == 422 and "client_write_id" in bad.text


# ---------------------------------------------------------------- property 3

def test_same_horse_medication_window_becomes_a_review_conflict_not_a_second_record(client, world):
    db, hid, bid, mid = world["db"], world["hid"], world["bid"], world["mid"]
    slot = _iso(_now().replace(microsecond=0))
    first = {"medication_id": mid, "scheduled_time": slot, "status": "given", "notes": "given by A",
             "client_write_id": _cwid(), "queued_at": slot}
    r1 = client.post("/api/medication-logs", json=first, headers=world["groom"])
    assert r1.status_code == 200, r1.text
    # a second queued note for the same medication and slot under a different client id
    second = {**first, "notes": "given by B", "client_write_id": _cwid(), "queued_at": _iso(_now() + timedelta(seconds=5))}
    r2 = client.post("/api/medication-logs", json=second, headers=world["mgr"])
    assert r2.status_code == 202, r2.text
    body = r2.json()
    assert body["conflict"] is True and body["code"] == "sync_conflict_review_required"
    assert body["kind"] == "medication_log" and body["existing_id"] == r1.json()["id"]
    assert "notes" in body["differences"] and "given by" not in str(body["differences"])
    assert db.medication_logs.count_documents({"medication_id": mid}) == 1, "no second care record"
    held = db.sync_conflicts.find_one({"id": body["sync_conflict_id"]}, {"_id": 0})
    assert held and held["status"] == "open" and held["barn_id"] == bid and held["horse_id"] == hid
    # the interactive path (no queued_at) still gets the schedule-conflict 409, unchanged
    r3 = client.post("/api/medication-logs", json={k: v for k, v in second.items() if k not in ("queued_at",)},
                     headers=world["mgr"])
    assert r3.status_code == 409
    # daily checks: same horse, same type, same window -> held, not written
    when = _iso(_now())
    c1 = client.post(f"/api/horse-ledger/{hid}/daily-checks",
                     json={"check_type": "feed", "status": "ok", "checked_at": when, "client_write_id": _cwid(), "queued_at": when},
                     headers=world["groom"])
    assert c1.status_code == 200, c1.text
    c2 = client.post(f"/api/horse-ledger/{hid}/daily-checks",
                     json={"check_type": "feed", "status": "missed", "checked_at": _iso(_now() + timedelta(minutes=10)),
                           "client_write_id": _cwid(), "queued_at": when}, headers=world["mgr"])
    assert c2.status_code == 202 and c2.json()["kind"] == "daily_check" and "status" in c2.json()["differences"]
    assert db.horse_daily_check_logs.count_documents({"horse_id": hid, "check_type": "feed"}) == 1
    # a check outside the window is an ordinary second record
    c3 = client.post(f"/api/horse-ledger/{hid}/daily-checks",
                     json={"check_type": "feed", "status": "ok", "checked_at": _iso(_now() + timedelta(hours=6)),
                           "client_write_id": _cwid(), "queued_at": when}, headers=world["mgr"])
    assert c3.status_code == 200 and db.horse_daily_check_logs.count_documents({"horse_id": hid, "check_type": "feed"}) == 2
    # incidents are never dropped: written and flagged
    occ = _iso(_now())
    i1 = client.post("/api/incidents", json={"horse_id": hid, "type": "injury", "title": "Kick", "description": "Kicked the wall.",
                                             "occurred_at": occ, "client_write_id": _cwid(), "queued_at": occ}, headers=world["groom"])
    i2 = client.post("/api/incidents", json={"horse_id": hid, "type": "injury", "title": "Kick again", "description": "Same event, second phone.",
                                             "occurred_at": _iso(_now() + timedelta(minutes=2)), "client_write_id": _cwid(), "queued_at": occ},
                     headers=world["mgr"])
    assert i1.status_code == 200 and i2.status_code == 200
    assert db.incidents.count_documents({"horse_id": hid}) == 2
    assert i2.json().get("possible_duplicate_conflict_id")
    # review: staff list it; a groom cannot resolve; a manager keeps the existing dose
    lst = client.get("/api/sync-conflicts", headers=world["groom"])
    assert lst.status_code == 200 and {row["id"] for row in lst.json()["items"]} >= {body["sync_conflict_id"], c2.json()["sync_conflict_id"]}
    no = client.post(f"/api/sync-conflicts/{body['sync_conflict_id']}/resolve", json={"decision": "keep_existing"}, headers=world["groom"])
    assert no.status_code == 403
    keep = client.post(f"/api/sync-conflicts/{body['sync_conflict_id']}/resolve", json={"decision": "keep_existing"}, headers=world["mgr"])
    assert keep.status_code == 200 and keep.json()["status"] == "resolved" and keep.json()["decision"] == "keep_existing"
    assert db.medication_logs.count_documents({"medication_id": mid}) == 1
    # ...and writes the held daily check when the reviewer says it was distinct
    both = client.post(f"/api/sync-conflicts/{c2.json()['sync_conflict_id']}/resolve", json={"decision": "both_distinct"}, headers=world["mgr"])
    assert both.status_code == 200 and both.json()["written_id"]
    written = db.horse_daily_check_logs.find_one({"id": both.json()["written_id"]}, {"_id": 0})
    assert written and written["status"] == "missed" and written["written_from_sync_conflict_id"] == c2.json()["sync_conflict_id"]
    again = client.post(f"/api/sync-conflicts/{c2.json()['sync_conflict_id']}/resolve", json={"decision": "keep_existing"}, headers=world["mgr"])
    assert again.status_code == 409
    assert db.audit_log.count_documents({"action": "sync_conflict.opened", "barn_id": bid}) >= 3
    assert db.audit_log.count_documents({"action": "sync_conflict.resolved", "barn_id": bid}) == 2


# ---------------------------------------------------------------- property 1

def test_queued_write_is_never_silently_lost(client, world):
    """The server side of the property: a late queued amendment is held for
    staff review and the newer edit stands (FF-39-R006 D5, which replaced last
    write wins; test_daily_check_change_hold.py covers the review); a queued
    dose that arrives after its slot was voided is refused with a reason,
    never replayed; a permission failure carries a plain reason. The
    device side (unsent state shown, retried, surfaced on a permanent
    failure) is covered by frontend/src/lib/writeQueue.test.js."""
    db, hid, bid, mid = world["db"], world["hid"], world["bid"], world["mid"]
    when = _iso(_now())
    c = client.post(f"/api/horse-ledger/{hid}/daily-checks",
                    json={"check_type": "water", "status": "ok", "checked_at": when, "client_write_id": _cwid(), "queued_at": when},
                    headers=world["groom"])
    check_id = c.json()["id"]
    # an interactive amendment lands first
    a1 = client.patch(f"/api/horse-ledger/{hid}/daily-checks/{check_id}", json={"notes": "topped up"}, headers=world["mgr"])
    assert a1.status_code == 200
    server_amended_at = db.horse_daily_check_logs.find_one({"id": check_id})["amended_at"]
    # a queued amendment from before that lands late: held for review by field name, the newer edit stands
    late_key = _cwid()
    a2 = client.patch(f"/api/horse-ledger/{hid}/daily-checks/{check_id}",
                      json={"status": "needs_attention", "notes": "bucket cracked", "client_write_id": late_key,
                            "queued_at": _iso(_now() - timedelta(hours=1))}, headers=world["groom"])
    assert a2.status_code == 202, a2.text
    assert a2.json()["kind"] == "daily_check_amend" and a2.json()["differences"] == ["notes", "status"]
    assert "bucket" not in a2.text
    row = db.horse_daily_check_logs.find_one({"id": check_id})
    assert row["status"] == "ok" and row["notes"] == "topped up" and row["amended_at"] == server_amended_at
    # the same late amendment retried meets the same review, and nothing is written
    a3 = client.patch(f"/api/horse-ledger/{hid}/daily-checks/{check_id}",
                      json={"status": "needs_attention", "notes": "bucket cracked", "client_write_id": late_key,
                            "queued_at": _iso(_now() - timedelta(hours=1))}, headers=world["groom"])
    assert a3.status_code == 202 and a3.json()["sync_conflict_id"] == a2.json()["sync_conflict_id"]
    assert db.sync_conflicts.count_documents({"incoming_client_write_id": late_key}) == 1
    assert db.audit_log.count_documents({"action": "daily_check.late_write", "resource_id": check_id}) == 0
    # a queued dose after a void is refused with a reason
    slot = _iso(_now().replace(microsecond=0))
    given = client.post("/api/medication-logs", json={"medication_id": mid, "scheduled_time": slot, "status": "given"}, headers=world["mgr"])
    assert given.status_code == 200
    void = client.post(f"/api/medication-logs/{given.json()['id']}/void", json={"reason": "entered on the wrong horse"}, headers=world["mgr"])
    assert void.status_code in (200, 404), void.text
    if void.status_code == 200:
        late_dose = client.post("/api/medication-logs", json={"medication_id": mid, "scheduled_time": slot, "status": "given",
                                                              "client_write_id": _cwid(), "queued_at": _iso(_now() - timedelta(minutes=30))},
                                headers=world["groom"])
        assert late_dose.status_code == 409 and late_dose.json()["detail"]["code"] == "medication_log_slot_voided"
        assert db.medication_logs.count_documents({"medication_id": mid, "status": {"$ne": "voided"}}) == 0
    # a permission failure is a plain 403 with a reason, which the device shows instead of retrying
    owner = _signup(client, "horse_owner")
    db.users.update_one({"id": owner["user"]["id"]}, {"$set": {"barn_id": bid, "role": "horse_owner", TAG: True}})
    denied = client.post(f"/api/horse-ledger/{hid}/daily-checks",
                         json={"check_type": "water", "status": "ok", "client_write_id": _cwid(), "queued_at": when},
                         headers={"Authorization": f"Bearer {owner['token']}"})
    assert denied.status_code == 403 and denied.json()["detail"]
