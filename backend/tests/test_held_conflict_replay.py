"""FF-39-R007: a held queued write replayed after a lost reply answers with the
conflict already opened for it. It never opens a second review item, and only
its author gets the held conflict back. Real app and MongoDB (WS-D4 world)."""
from __future__ import annotations

from datetime import timedelta

from test_field_reliability_d4 import _cwid, _iso, _now, _staff, world  # noqa: F401  (fixture)


def _held_medication(client, world):
    slot = _iso(_now().replace(microsecond=0))
    first = {"medication_id": world["mid"], "scheduled_time": slot, "status": "given", "notes": "given by A",
             "client_write_id": _cwid(), "queued_at": slot}
    assert client.post("/api/medication-logs", json=first, headers=world["groom"]).status_code == 200
    second = {**first, "notes": "given by B", "client_write_id": _cwid(), "queued_at": _iso(_now() + timedelta(seconds=5))}
    held = client.post("/api/medication-logs", json=second, headers=world["mgr"])
    assert held.status_code == 202, held.text
    return second, held.json()


def test_a_replayed_held_medication_log_returns_the_same_conflict(client, world):
    second, body = _held_medication(client, world)
    again = client.post("/api/medication-logs", json=second, headers=world["mgr"])
    assert again.status_code == 202, again.text
    assert again.json()["sync_conflict_id"] == body["sync_conflict_id"]
    assert world["db"].sync_conflicts.count_documents({"incoming_client_write_id": second["client_write_id"]}) == 1
    assert world["db"].medication_logs.count_documents({"medication_id": world["mid"]}) == 1


def test_a_replayed_held_daily_check_returns_the_same_conflict(client, world):
    hid, when = world["hid"], _iso(_now())
    assert client.post(f"/api/horse-ledger/{hid}/daily-checks", headers=world["groom"],
                       json={"check_type": "feed", "status": "ok", "checked_at": when, "client_write_id": _cwid(),
                             "queued_at": when}).status_code == 200
    held_body = {"check_type": "feed", "status": "missed", "checked_at": _iso(_now() + timedelta(minutes=10)),
                 "client_write_id": _cwid(), "queued_at": when}
    first = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=held_body, headers=world["mgr"])
    again = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=held_body, headers=world["mgr"])
    assert first.status_code == again.status_code == 202, again.text
    assert again.json()["sync_conflict_id"] == first.json()["sync_conflict_id"]
    assert world["db"].sync_conflicts.count_documents({"incoming_client_write_id": held_body["client_write_id"]}) == 1


def test_another_person_presenting_the_held_id_gets_nothing(client, world):
    second, body = _held_medication(client, world)
    other, _ = _staff(client, world["db"], world["bid"], "groom")
    refused = client.post("/api/medication-logs", json=second, headers=other)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "client_write_id_in_use"
    assert body["sync_conflict_id"] not in refused.text
    assert world["db"].sync_conflicts.count_documents({"incoming_client_write_id": second["client_write_id"]}) == 1
