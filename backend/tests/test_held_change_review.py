"""FF-39-R006 D4: a held write's values show only in its own review, to people who may read its record, and a decision
is taken against the version that review showed.

- The held-writes list names the fields that differ and sends no values.
- ``GET /sync-conflicts/{id}/comparison`` shows the record as it is now beside the held write, with when and by whom the
  held write was made. It is refused to anyone who may not read the record: someone outside barn staff, someone the
  owner removed from the horse, and anyone in another barn.
- A decision on a held daily-check change sends the check version its screen showed. A second screen opened before
  another reviewer's Apply is refused, reads again, and then decides on the carried change.

Real app and MongoDB, through the D4 world fixture.
"""
from __future__ import annotations

from datetime import timedelta

from test_daily_check_change_hold import _check, _late_change, _manager_edits
from test_field_reliability_d4 import _barn, _cwid, _horse, _iso, _now, _staff, world  # noqa: F401  (fixture)

COMPARED_AGAIN = "This check changed after you opened this list. Look at this change again before you choose."


def _two_held(client, world):
    """Two of the groom's offline changes to one check, both held behind the manager's newer edit."""
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    older = _late_change(notes="made first", queued_at=_iso(_now() - timedelta(minutes=60)))
    newer = _late_change(notes="made second", queued_at=_iso(_now() - timedelta(minutes=30)))
    held = [client.patch(url, json=body, headers=world["groom"]) for body in (older, newer)]
    assert [h.status_code for h in held] == [202, 202], [h.text for h in held]
    return check_id, url, [h.json()["sync_conflict_id"] for h in held]


def _listed(client, headers, conflict_id):
    listed = client.get("/api/sync-conflicts", headers=headers)
    assert listed.status_code == 200, listed.text
    rows = [row for row in listed.json()["items"] if row["id"] == conflict_id]
    assert len(rows) == 1, listed.text
    return rows[0], listed.text


def _resolve(client, headers, conflict_id, decision, **version):
    return client.post(f"/api/sync-conflicts/{conflict_id}/resolve", json={"decision": decision, **version},
                       headers=headers)


def test_the_held_list_names_the_fields_that_differ_and_sends_no_values(client, world):
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    held = client.patch(url, json=_late_change(), headers=world["groom"])
    assert held.status_code == 202, held.text
    row, text = _listed(client, world["groom"], held.json()["sync_conflict_id"])
    assert "incoming" not in row
    assert "bucket cracked" not in text and "needs_attention" not in text
    assert row["differences"] == ["notes", "payload", "status"]
    assert row["existing_amended_at"] == world["db"].horse_daily_check_logs.find_one({"id": check_id})["amended_at"]


def test_the_comparison_shows_the_check_as_it_is_beside_the_held_change(client, world):
    db = world["db"]
    db.users.update_one({"id": world["groom_id"]}, {"$set": {"full_name": "Pat Groom"}})
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    body = _late_change()
    held = client.patch(url, json=body, headers=world["groom"]).json()
    compared = client.get(f"/api/sync-conflicts/{held['sync_conflict_id']}/comparison", headers=world["groom"])
    assert compared.status_code == 200, compared.text
    answer = compared.json()
    check = db.horse_daily_check_logs.find_one({"id": check_id})
    fields = {f["field"]: f for f in answer["fields"]}
    assert fields["notes"] == {"field": "notes", "current": "topped up", "proposed": "bucket cracked", "differs": True}
    assert fields["status"] == {"field": "status", "current": "ok", "proposed": "needs_attention", "differs": True}
    assert fields["payload"]["proposed"] == {"water": {"bucket_ok": False}} and fields["payload"]["differs"] is True
    assert answer["kind"] == "daily_check_amend" and answer["item_label"] == "water"
    assert answer["held_at"] == body["queued_at"]
    assert answer["held_by_name"] == "Pat Groom"
    assert answer["record_at"] == check["amended_at"]
    assert answer["existing_amended_at"] == check["amended_at"] and answer["edited_since_hold"] is False
    # Only the compared fields: nothing else of the held write or the check, and none of the check's bookkeeping.
    assert set(fields) == {"notes", "payload", "status"}
    assert "client_write_id" not in compared.text and world["mgr_id"] not in compared.text


def test_the_comparison_says_when_the_check_was_edited_after_the_hold(client, world):
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    held = client.patch(url, json=_late_change(), headers=world["groom"]).json()
    again = client.patch(url, json={"notes": "edited meanwhile"}, headers=world["mgr"])
    assert again.status_code == 200, again.text
    answer = client.get(f"/api/sync-conflicts/{held['sync_conflict_id']}/comparison", headers=world["mgr"]).json()
    assert answer["edited_since_hold"] is True
    assert {f["field"]: f["current"] for f in answer["fields"]}["notes"] == "edited meanwhile"
    # The version it names is the one the change was held at, which Apply checks: not the check's newer one.
    held_at_version = world["db"].sync_conflicts.find_one({"id": held["sync_conflict_id"]})["existing_amended_at"]
    check_version = world["db"].horse_daily_check_logs.find_one({"id": check_id})["amended_at"]
    assert answer["existing_amended_at"] == held_at_version != check_version


def test_a_change_is_compared_only_on_the_fields_it_sets(client, world):
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    body = {"notes": "only the note", "client_write_id": _cwid(), "queued_at": _iso(_now() - timedelta(hours=1)),
            "base_amended_at": None}
    held = client.patch(url, json=body, headers=world["groom"])
    assert held.status_code == 202, held.text
    answer = client.get(f"/api/sync-conflicts/{held.json()['sync_conflict_id']}/comparison", headers=world["mgr"]).json()
    assert [f["field"] for f in answer["fields"]] == ["notes"]


def test_a_stripe_shaped_id_in_a_held_note_is_redacted_in_the_comparison(client, world):
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    held = client.patch(url, json=_late_change(notes="refund cus_ABCDEFGHIJKLMNOP"), headers=world["groom"]).json()
    compared = client.get(f"/api/sync-conflicts/{held['sync_conflict_id']}/comparison", headers=world["mgr"])
    assert {f["field"]: f["proposed"] for f in compared.json()["fields"]}["notes"] == "refund [stripe_id_redacted]"
    assert "cus_ABCDEFGHIJKLMNOP" not in compared.text


def test_a_held_medication_note_is_compared_with_the_note_it_matched(client, world):
    db, mid = world["db"], world["mid"]
    db.users.update_one({"id": world["mgr_id"]}, {"$set": {"full_name": "Sam Manager"}})
    slot = _iso(_now().replace(microsecond=0))
    first = {"medication_id": mid, "scheduled_time": slot, "status": "given", "notes": "given by A",
             "client_write_id": _cwid(), "queued_at": slot}
    assert client.post("/api/medication-logs", json=first, headers=world["groom"]).status_code == 200
    second = {**first, "notes": "given by B", "client_write_id": _cwid(), "queued_at": _iso(_now() + timedelta(seconds=5))}
    held = client.post("/api/medication-logs", json=second, headers=world["mgr"])
    assert held.status_code == 202, held.text
    answer = client.get(f"/api/sync-conflicts/{held.json()['sync_conflict_id']}/comparison", headers=world["groom"]).json()
    fields = {f["field"]: f for f in answer["fields"]}
    assert set(fields) == {"status", "notes", "scheduled_time"}
    assert fields["notes"]["current"] == "given by A" and fields["notes"]["proposed"] == "given by B"
    assert fields["notes"]["differs"] is True and fields["status"]["differs"] is False
    assert answer["held_by_name"] == "Sam Manager"
    assert "existing_amended_at" not in answer


def test_a_medication_notes_comparison_is_fenced_through_the_horse_its_medication_is_now_on(client, world):
    """A merge since the hold moves the medication to the kept horse; whoever is removed from that horse reads neither
    the note nor its comparison."""
    db, mid = world["db"], world["mid"]
    slot = _iso(_now().replace(microsecond=0))
    first = {"medication_id": mid, "scheduled_time": slot, "status": "given", "notes": "given by A",
             "client_write_id": _cwid(), "queued_at": slot}
    assert client.post("/api/medication-logs", json=first, headers=world["groom"]).status_code == 200
    second = {**first, "notes": "given by B", "client_write_id": _cwid(), "queued_at": _iso(_now() + timedelta(seconds=5))}
    conflict_id = client.post("/api/medication-logs", json=second, headers=world["mgr"]).json()["sync_conflict_id"]
    kept = _horse(db, world["bid"])
    db.medications.update_one({"id": mid}, {"$set": {"horse_id": kept}})
    removed, removed_id = _staff(client, db, world["bid"], "barn_manager")
    db.horses.update_one({"id": kept}, {"$set": {"removed_custodian_user_ids": [removed_id]}})
    path = f"/api/sync-conflicts/{conflict_id}/comparison"
    fenced = client.get(path, headers=removed)
    assert fenced.status_code == 404 and "given by B" not in fenced.text
    assert client.get(path, headers=world["groom"]).status_code == 200


def test_the_comparison_is_refused_to_anyone_who_may_not_read_the_record(client, world):
    db = world["db"]
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    conflict_id = client.patch(url, json=_late_change(), headers=world["groom"]).json()["sync_conflict_id"]
    path = f"/api/sync-conflicts/{conflict_id}/comparison"
    owner, _ = _staff(client, db, world["bid"], "horse_owner")
    assert client.get(path, headers=owner).status_code == 403
    removed, removed_id = _staff(client, db, world["bid"], "barn_manager")
    db.horses.update_one({"id": world["hid"]}, {"$set": {"removed_custodian_user_ids": [removed_id]}})
    fenced = client.get(path, headers=removed)
    assert fenced.status_code == 404 and "bucket cracked" not in fenced.text
    elsewhere, _ = _staff(client, db, _barn(db), "barn_manager")
    assert client.get(path, headers=elsewhere).status_code == 404
    assert client.get(path, headers=world["groom"]).status_code == 200


def test_two_reviewers_on_two_screens_the_older_screens_apply_is_refused_until_it_reads_again(client, world):
    db = world["db"]
    check_id, _url, (first, second) = _two_held(client, world)
    other, _ = _staff(client, db, world["bid"], "barn_manager")
    # Both screens open the list before either reviewer acts.
    first_seen, _ = _listed(client, world["mgr"], first)
    second_seen, _ = _listed(client, other, second)
    applied = _resolve(client, world["mgr"], first, "write_incoming",
                       existing_amended_at=first_seen["existing_amended_at"])
    assert applied.status_code == 200, applied.text
    after_first = db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0})
    assert after_first["notes"] == "made first"
    # The second screen still shows the change against the check before that Apply.
    stale = _resolve(client, other, second, "write_incoming", existing_amended_at=second_seen["existing_amended_at"])
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"] == {"code": "sync_conflict_version_changed", "message": COMPARED_AGAIN}
    assert db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0}) == after_first
    assert db.sync_conflicts.find_one({"id": second})["status"] == "open"
    # Read again: the change is now shown against the check as the first Apply left it, and applies.
    reread, _ = _listed(client, other, second)
    assert reread["existing_amended_at"] == after_first["amended_at"] != second_seen["existing_amended_at"]
    assert _resolve(client, other, second, "write_incoming",
                    existing_amended_at=reread["existing_amended_at"]).status_code == 200
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "made second"


def test_keep_existing_from_the_older_screen_is_refused_too(client, world):
    db = world["db"]
    check_id, _url, (first, second) = _two_held(client, world)
    second_seen, _ = _listed(client, world["mgr"], second)
    assert _resolve(client, world["mgr"], first, "write_incoming").status_code == 200
    stale = _resolve(client, world["mgr"], second, "keep_existing",
                     existing_amended_at=second_seen["existing_amended_at"])
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "sync_conflict_version_changed", stale.text
    assert db.sync_conflicts.find_one({"id": second})["status"] == "open"


def test_a_decision_that_names_no_version_is_taken_as_before(client, world):
    """A card opened before this change sends the decision alone; it reloads after every decision, so one screen is
    shown the carried change before it can act on it."""
    db = world["db"]
    check_id, _url, (first, second) = _two_held(client, world)
    assert _resolve(client, world["mgr"], first, "write_incoming").status_code == 200
    assert _resolve(client, world["mgr"], second, "write_incoming").status_code == 200
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "made second"


def test_a_version_is_only_checked_for_a_held_change(client, world):
    """A held duplicate is never merged into the record it matched, so its decision does not depend on that record's
    version."""
    when = _iso(_now())
    first = client.post(f"/api/horse-ledger/{world['hid']}/daily-checks", headers=world["groom"],
                        json={"check_type": "feed", "status": "ok", "checked_at": when, "client_write_id": _cwid(),
                              "queued_at": when})
    assert first.status_code == 200, first.text
    held = client.post(f"/api/horse-ledger/{world['hid']}/daily-checks", headers=world["mgr"],
                       json={"check_type": "feed", "status": "missed", "checked_at": _iso(_now() + timedelta(minutes=10)),
                             "client_write_id": _cwid(), "queued_at": when})
    assert held.status_code == 202 and held.json()["kind"] == "daily_check", held.text
    kept = _resolve(client, world["mgr"], held.json()["sync_conflict_id"], "keep_existing",
                    existing_amended_at="2000-01-01T00:00:00+00:00")
    assert kept.status_code == 200, kept.text
