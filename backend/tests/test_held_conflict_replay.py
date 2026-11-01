"""FF-39-R007: a held queued write replayed after a lost reply answers with the
conflict already opened for it. It never opens a second review item, and only
its author gets the held conflict back. Real app and MongoDB (WS-D4 world)."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from fastapi import HTTPException
from test_field_reliability_d4 import _cwid, _iso, _now, _staff, world  # noqa: F401  (fixture)

from core import field_reliability as _fr  # noqa: E402  (path set by the import above)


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


def test_a_replay_after_staff_kept_the_existing_record_gets_a_final_answer(client, world):
    second, body = _held_medication(client, world)
    resolved = client.post(f"/api/sync-conflicts/{body['sync_conflict_id']}/resolve",
                           json={"decision": "keep_existing"}, headers=world["mgr"])
    assert resolved.status_code == 200, resolved.text
    again = client.post("/api/medication-logs", json=second, headers=world["mgr"])
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["code"] == "sync_conflict_resolved"
    assert "kept the existing record" in again.json()["detail"]["message"]
    assert world["db"].sync_conflicts.count_documents({"incoming_client_write_id": second["client_write_id"]}) == 1
    assert world["db"].medication_logs.count_documents({"medication_id": world["mid"]}) == 1


def test_a_replay_meets_its_conflict_even_after_the_original_match_changed(client, world):
    hid, when = world["hid"], _iso(_now())
    original = client.post(f"/api/horse-ledger/{hid}/daily-checks", headers=world["groom"],
                           json={"check_type": "feed", "status": "ok", "checked_at": when, "client_write_id": _cwid(),
                                 "queued_at": when})
    held_body = {"check_type": "feed", "status": "missed", "checked_at": _iso(_now() + timedelta(minutes=10)),
                 "client_write_id": _cwid(), "queued_at": when}
    first = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=held_body, headers=world["mgr"])
    assert first.status_code == 202
    # The match moves out of the window, so a fresh write would no longer conflict.
    world["db"].horse_daily_check_logs.update_one({"id": original.json()["id"]},
                                                  {"$set": {"checked_at": _iso(_now() - timedelta(hours=6))}})
    again = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=held_body, headers=world["mgr"])
    assert again.status_code == 202 and again.json()["sync_conflict_id"] == first.json()["sync_conflict_id"]
    assert world["db"].horse_daily_check_logs.count_documents({"client_write_id": held_body["client_write_id"]}) == 0


def _held_daily_check(client, world):
    hid, when = world["hid"], _iso(_now())
    assert client.post(f"/api/horse-ledger/{hid}/daily-checks", headers=world["groom"],
                       json={"check_type": "feed", "status": "ok", "checked_at": when, "client_write_id": _cwid(),
                             "queued_at": when}).status_code == 200
    held_body = {"check_type": "feed", "status": "missed", "checked_at": _iso(_now() + timedelta(minutes=10)),
                 "client_write_id": _cwid(), "queued_at": when}
    first = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=held_body, headers=world["mgr"])
    assert first.status_code == 202, first.text
    return held_body, first.json()


def test_daily_check_replays_after_keep_existing_and_by_another_person(client, world):
    held_body, body = _held_daily_check(client, world)
    url = f"/api/horse-ledger/{world['hid']}/daily-checks"
    other, _ = _staff(client, world["db"], world["bid"], "groom")
    refused = client.post(url, json=held_body, headers=other)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "client_write_id_in_use"
    assert client.post(f"/api/sync-conflicts/{body['sync_conflict_id']}/resolve",
                       json={"decision": "keep_existing"}, headers=world["mgr"]).status_code == 200
    again = client.post(url, json=held_body, headers=world["mgr"])
    assert again.status_code == 409 and again.json()["detail"]["code"] == "sync_conflict_resolved"
    assert world["db"].horse_daily_check_logs.count_documents({"client_write_id": held_body["client_write_id"]}) == 0


def test_a_replay_after_staff_wrote_the_entry_returns_the_written_record_to_its_author_only(client, world):
    second, body = _held_medication(client, world)
    resolved = client.post(f"/api/sync-conflicts/{body['sync_conflict_id']}/resolve",
                           json={"decision": "write_incoming"}, headers=world["mgr"])
    assert resolved.status_code == 200, resolved.text
    again = client.post("/api/medication-logs", json=second, headers=world["mgr"])
    assert again.status_code == 200 and again.json().get("id"), again.text
    other, _ = _staff(client, world["db"], world["bid"], "groom")
    assert client.post("/api/medication-logs", json=second, headers=other).status_code == 409
    assert world["db"].medication_logs.count_documents({"medication_id": world["mid"]}) == 2


def test_a_replay_after_the_written_entry_was_removed_gets_the_conflict_answer_with_its_id(client, world):
    second, body = _held_medication(client, world)
    resolved = client.post(f"/api/sync-conflicts/{body['sync_conflict_id']}/resolve",
                           json={"decision": "write_incoming"}, headers=world["mgr"])
    written_id = world["db"].sync_conflicts.find_one({"id": body["sync_conflict_id"]})["written_id"]
    assert resolved.status_code == 200 and written_id
    world["db"].medication_logs.delete_one({"id": written_id})      # the record path now misses
    again = client.post("/api/medication-logs", json=second, headers=world["mgr"])
    assert again.status_code == 200, again.text
    assert again.json()["duplicate"] is True and again.json()["id"] == written_id
    assert world["db"].medication_logs.count_documents({"medication_id": world["mid"]}) == 1


class _Async:
    """Just enough of a Motor collection over the test's pymongo one."""

    def __init__(self, coll, stale_first_lookup):
        self.coll, self.stale = coll, stale_first_lookup

    async def find_one(self, *args, **kwargs):
        if self.stale:
            self.stale = False          # the racing replay's lookup ran before the first insert
            return None
        return self.coll.find_one(*args, **kwargs)

    async def insert_one(self, doc):
        return self.coll.insert_one(doc)


def test_two_replays_racing_past_the_lookup_still_share_one_conflict(client, world):
    second, body = _held_medication(client, world)
    row = world["db"].sync_conflicts.find_one({"id": body["sync_conflict_id"]})

    def race(user):
        stale_db = {_fr.SYNC_CONFLICTS: _Async(world["db"].sync_conflicts, stale_first_lookup=True)}
        return asyncio.run(_fr.open_sync_conflict(
            stale_db, kind=row["kind"], barn_id=row["barn_id"], horse_id=row["horse_id"], existing={},
            incoming=row["incoming"], client_write_id=second["client_write_id"], queued_at=None,
            user=user, compare_keys=()))

    assert race({"id": row["queued_by_user_id"]})["id"] == body["sync_conflict_id"]
    with pytest.raises(HTTPException) as other:
        race({"id": "someone-else"})
    assert other.value.status_code == 409
    assert world["db"].sync_conflicts.count_documents({"incoming_client_write_id": second["client_write_id"]}) == 1


def test_barn_management_resolves_a_held_conflict_and_other_staff_do_not(client, world):
    """Lead, 31 Oct: a barn owner is barn management (barn_scope.is_barn_management), so it resolves held conflicts
    like admin and barn_manager; a groom or a working student lists them but does not resolve them."""
    from test_field_reliability_d4 import _staff
    owner, _ = _staff(client, world["db"], world["bid"], "barn_owner")
    student, _ = _staff(client, world["db"], world["bid"], "working_student")
    _, body = _held_medication(client, world)
    url = f"/api/sync-conflicts/{body['sync_conflict_id']}/resolve"
    for other in (world["groom"], student):
        refused = client.post(url, json={"decision": "keep_existing"}, headers=other)
        assert refused.status_code == 403 and "barn management" in refused.text
    other_barn_owner, _ = _staff(client, world["db"], "barn-elsewhere", "barn_owner")
    assert client.post(url, json={"decision": "keep_existing"}, headers=other_barn_owner).status_code == 404
    resolved = client.post(url, json={"decision": "keep_existing"}, headers=owner)
    assert resolved.status_code == 200, resolved.text
