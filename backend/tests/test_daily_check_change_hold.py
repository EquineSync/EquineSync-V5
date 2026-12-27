"""FF-39-R006 D5: a queued daily-check change that lands after a newer edit is held for staff review, the same way a
queued duplicate is held. It no longer overwrites the newer edit (the WS-D4 "last write wins" rule this replaces). A
person's own changes, sent in the order they were made, still apply. The held change is applied only when barn
management chooses Apply This Change, through the ledger's own amendment path (its audit row and its alert).
Real app and MongoDB (the WS-D4 world)."""
from __future__ import annotations

from datetime import timedelta

from test_field_reliability_d4 import _cwid, _iso, _now, _staff, world  # noqa: F401  (fixture)


def _check(client, world):
    when = _iso(_now())
    created = client.post(f"/api/horse-ledger/{world['hid']}/daily-checks", headers=world["groom"],
                          json={"check_type": "water", "status": "ok", "notes": "start", "checked_at": when,
                                "client_write_id": _cwid(), "queued_at": when})
    assert created.status_code == 200, created.text
    return created.json()["id"], f"/api/horse-ledger/{world['hid']}/daily-checks/{created.json()['id']}"


def _manager_edits(client, world, url):
    """A newer edit, made on the server after the groom's offline change below."""
    edited = client.patch(url, json={"notes": "topped up"}, headers=world["mgr"])
    assert edited.status_code == 200, edited.text


def _late_change(**extra):
    """The groom's change, made an hour ago on a phone that was offline, before the manager's edit."""
    return {"status": "needs_attention", "notes": "bucket cracked", "payload": {"water": {"bucket_ok": False}},
            "client_write_id": _cwid(), "queued_at": _iso(_now() - timedelta(hours=1)), "base_amended_at": None,
            **extra}


def _held(client, world):
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    body = _late_change()
    held = client.patch(url, json=body, headers=world["groom"])
    assert held.status_code == 202, held.text
    return check_id, url, body, held.json()


def test_a_late_change_is_held_and_the_newer_edit_stands(client, world):
    db = world["db"]
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    before = db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0})
    body = _late_change()
    held = client.patch(url, json=body, headers=world["groom"])
    assert held.status_code == 202, held.text
    answer = held.json()
    assert answer["conflict"] is True and answer["code"] == "sync_conflict_review_required"
    assert answer["kind"] == "daily_check_amend" and answer["existing_id"] == check_id
    assert answer["differences"] == ["notes", "payload", "status"]
    assert "bucket cracked" not in held.text and "topped up" not in held.text
    assert answer["message"] == ("This change arrived after a newer edit to the same check. It is held for staff "
                                 "review and was not applied.")
    # The check keeps the manager's edit: nothing of the late change was written, and no alert came of it.
    assert db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0}) == before
    assert db.horse_ledger_alerts.count_documents({"source_check_id": check_id}) == 0
    row = db.sync_conflicts.find_one({"id": answer["sync_conflict_id"]}, {"_id": 0})
    assert row["status"] == "open" and row["horse_id"] == world["hid"] and row["item_label"] == "water"
    assert row["incoming"]["notes"] == "bucket cracked" and row["queued_by_user_id"] == world["groom_id"]


def test_a_change_from_a_stale_base_is_held_even_when_the_phone_clock_runs_ahead(client, world):
    """The phone's clock can be behind or ahead; the base the change was made from still shows it missed the edit."""
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    body = _late_change(queued_at=_iso(_now() + timedelta(minutes=5)), base_amended_at="2026-01-01T00:00:00+00:00")
    held = client.patch(url, json=body, headers=world["groom"])
    assert held.status_code == 202, held.text
    assert world["db"].horse_daily_check_logs.find_one({"id": check_id})["notes"] == "topped up"


def test_a_change_made_from_a_never_amended_check_is_held_after_a_newer_edit(client, world):
    """Its base is null, the check as the groom saw it; the device clock (here after the edit) does not decide."""
    db = world["db"]
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    held = client.patch(url, json=_late_change(queued_at=_iso(_now() + timedelta(minutes=1))), headers=world["groom"])
    assert held.status_code == 202, held.text
    assert held.json()["kind"] == "daily_check_amend"
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "topped up"


def test_a_change_made_from_the_current_check_applies_when_the_phone_clock_runs_behind(client, world):
    db = world["db"]
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    seen = db.horse_daily_check_logs.find_one({"id": check_id})["amended_at"]
    body = _late_change(queued_at=_iso(_now() - timedelta(hours=2)), base_amended_at=seen)
    applied = client.patch(url, json=body, headers=world["groom"])
    assert applied.status_code == 200, applied.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "bucket cracked"
    assert db.sync_conflicts.count_documents({"existing_id": check_id}) == 0
    assert db.audit_log.count_documents({"action": "daily_check.late_write", "resource_id": check_id}) == 0


def test_a_replayed_held_change_meets_its_conflict_and_only_its_author_does(client, world):
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    again = client.patch(url, json=body, headers=world["groom"])
    assert again.status_code == 202, again.text
    assert again.json()["sync_conflict_id"] == answer["sync_conflict_id"]
    assert db.sync_conflicts.count_documents({"incoming_client_write_id": body["client_write_id"]}) == 1
    other, _ = _staff(client, db, world["bid"], "barn_manager")
    refused = client.patch(url, json=body, headers=other)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "client_write_id_in_use", refused.text
    assert answer["sync_conflict_id"] not in refused.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "topped up"


def test_a_persons_own_changes_sent_in_the_order_made_still_apply(client, world):
    """Offline, the groom changes the check twice. The second was made after the first, so it is newer than the
    first, even though its base predates the first being sent."""
    db = world["db"]
    check_id, url = _check(client, world)
    first = {"notes": "first change", "client_write_id": _cwid(), "queued_at": _iso(_now() - timedelta(minutes=30)),
             "base_amended_at": None}
    assert client.patch(url, json=first, headers=world["groom"]).status_code == 200
    second = {"notes": "second change", "client_write_id": _cwid(), "queued_at": _iso(_now() - timedelta(minutes=20)),
              "base_amended_at": None}
    applied = client.patch(url, json=second, headers=world["groom"])
    assert applied.status_code == 200, applied.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "second change"
    assert db.sync_conflicts.count_documents({"existing_id": check_id}) == 0
    # It landed over a newer server stamp, so the late-landing audit row still records it, by field name only.
    audit = db.audit_log.find_one({"action": "daily_check.late_write", "resource_id": check_id})
    assert audit and audit["metadata"]["fields"] == ["notes"] and "second change" not in str(audit)


def test_a_persons_older_change_after_their_newer_one_is_held(client, world):
    db = world["db"]
    check_id, url = _check(client, world)
    newer = {"notes": "made second, sent first", "client_write_id": _cwid(), "queued_at": _iso(_now() - timedelta(minutes=5))}
    assert client.patch(url, json=newer, headers=world["groom"]).status_code == 200
    older = {"notes": "made first, sent second", "client_write_id": _cwid(),
             "queued_at": _iso(_now() - timedelta(minutes=50)), "base_amended_at": None}
    held = client.patch(url, json=older, headers=world["groom"])
    assert held.status_code == 202, held.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "made second, sent first"


def test_keep_existing_leaves_the_check_and_the_replay_gets_a_final_answer(client, world):
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    before = db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0})
    kept = client.post(f"/api/sync-conflicts/{answer['sync_conflict_id']}/resolve", json={"decision": "keep_existing"},
                       headers=world["mgr"])
    assert kept.status_code == 200 and kept.json()["status"] == "resolved", kept.text
    assert db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0}) == before
    again = client.patch(url, json=body, headers=world["groom"])
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["code"] == "sync_conflict_resolved"
    assert again.json()["detail"]["message"] == ("Staff reviewed this change and kept the check as it was; the change "
                                                 "was not applied.")
    # Someone else presenting the held id after the review learns nothing of it.
    other, _ = _staff(client, db, world["bid"], "barn_manager")
    refused = client.patch(url, json=body, headers=other)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "client_write_id_in_use", refused.text
    assert answer["sync_conflict_id"] not in refused.text


def test_apply_this_change_writes_it_through_the_ledger_with_its_alert(client, world):
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    audits = db.horse_ledger_audit.count_documents({"horse_id": world["hid"], "section": "daily_checks"})
    applied = client.post(f"/api/sync-conflicts/{answer['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert applied.status_code == 200, applied.text
    assert applied.json()["written_id"] == check_id and applied.json()["decision"] == "write_incoming"
    row = db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0})
    assert row["status"] == "needs_attention" and row["notes"] == "bucket cracked"
    assert row["payload"]["water"] == {"bucket_ok": False}
    assert body["client_write_id"] in (row.get("applied_amend_client_write_ids") or [])
    assert row.get("last_reviewed_amended_at") == row["amended_at"]   # the version this Apply wrote
    # The ledger's own amendment path ran: its audit row and the alert the change calls for.
    assert db.horse_ledger_audit.count_documents({"horse_id": world["hid"], "section": "daily_checks"}) == audits + 1
    assert db.horse_ledger_audit.find_one({"id": f"hla_{answer['sync_conflict_id']}"})   # one row per applied change
    alert = db.horse_ledger_alerts.find_one({"source_check_id": check_id}, {"_id": 0})
    assert alert and alert["severity"] == "urgent" and "water.bucket_ok=false" in alert["triggers"]
    # The device's replay is the change already applied.
    again = client.patch(url, json=body, headers=world["groom"])
    assert again.status_code == 200 and again.json().get("duplicate") is True, again.text
    # The reads never carry the bookkeeping that ordered it.
    listed = client.get(f"/api/horse-ledger/{world['hid']}/daily-checks", headers=world["groom"])
    assert listed.status_code == 200
    for item in listed.json()["items"]:
        assert not {"amended_by_user_id", "last_amend_made_at", "amend_made_at_by", "last_reviewed_amended_at"} & set(item)


def test_after_a_reviewer_applies_a_change_its_authors_next_late_change_is_held(client, world):
    """The applied change sits beside the manager's newer edit, so it cannot vouch for the groom's next change."""
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    applied = client.post(f"/api/sync-conflicts/{answer['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert applied.status_code == 200, applied.text
    later = {"notes": "made after the first, before seeing the edit", "client_write_id": _cwid(),
             "queued_at": _iso(_now() - timedelta(minutes=50)), "base_amended_at": None}
    held = client.patch(url, json=later, headers=world["groom"])
    assert held.status_code == 202, held.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "bucket cracked"
    # The applied change is the reviewer's, at the time of the review; the audit row and the held row name the groom.
    row = db.horse_daily_check_logs.find_one({"id": check_id})
    assert row["amended_by_user_id"] == world["mgr_id"] and row["last_amend_made_at"] == row["amended_at"]
    assert db.sync_conflicts.find_one({"id": answer["sync_conflict_id"]})["queued_by_user_id"] == world["groom_id"]


def test_an_older_held_change_is_not_applied_over_the_same_persons_later_one_whoever_edited_since(client, world):
    """The groom's later change is on the check, then someone else edits, then the groom's older offline change
    arrives and is held. Applying it would put back the groom's own older values."""
    db = world["db"]
    check_id, url = _check(client, world)
    newer = {"notes": "made second, sent first", "client_write_id": _cwid(),
             "queued_at": _iso(_now() - timedelta(minutes=10)), "base_amended_at": None}
    assert client.patch(url, json=newer, headers=world["groom"]).status_code == 200
    assert client.patch(url, json={"status": "ok"}, headers=world["mgr"]).status_code == 200
    held = client.patch(url, json=_late_change(notes="made first, sent second"), headers=world["groom"])
    assert held.status_code == 202, held.text
    refused = client.post(f"/api/sync-conflicts/{held.json()['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == ("A later change by the same person is already on this check, so this older "
                                        "change cannot be applied. Choose Keep Existing.")
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "made second, sent first"
    assert db.sync_conflicts.find_one({"id": held.json()["sync_conflict_id"]})["status"] == "open"
    kept = client.post(f"/api/sync-conflicts/{held.json()['sync_conflict_id']}/resolve",
                       json={"decision": "keep_existing"}, headers=world["mgr"])
    assert kept.status_code == 200, kept.text


def test_apply_is_refused_when_the_check_was_edited_after_the_hold(client, world):
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    assert db.sync_conflicts.find_one({"id": answer["sync_conflict_id"]})["existing_amended_at"] \
        == db.horse_daily_check_logs.find_one({"id": check_id})["amended_at"]
    assert client.patch(url, json={"notes": "edited again, after the hold"}, headers=world["mgr"]).status_code == 200
    before = db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0})
    refused = client.post(f"/api/sync-conflicts/{answer['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == ("This check was edited after this change was held, so it cannot be applied. "
                                        "Choose Keep Existing.")
    assert db.horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0}) == before
    assert db.sync_conflicts.find_one({"id": answer["sync_conflict_id"]})["status"] == "open"


def test_a_managers_online_edit_between_a_grooms_two_queued_changes_holds_both(client, world):
    """Offline, the groom changes the check twice, once before and once after the manager's online edit. Neither
    change saw that edit, so both are held."""
    db = world["db"]
    check_id, url = _check(client, world)
    before_edit = _late_change(notes="first", queued_at=_iso(_now() - timedelta(minutes=5)))
    _manager_edits(client, world, url)
    after_edit = _late_change(notes="second", queued_at=_iso(_now() + timedelta(seconds=30)))
    for body in (before_edit, after_edit):
        held = client.patch(url, json=body, headers=world["groom"])
        assert held.status_code == 202, held.text
    assert db.sync_conflicts.count_documents({"existing_id": check_id, "status": "open"}) == 2
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "topped up"


def test_a_late_change_to_a_check_amended_before_this_change_is_held(client, world):
    """A check amended before the server kept who made the last change: no change on it vouches for a late one."""
    db = world["db"]
    check_id, url = _check(client, world)
    db.horse_daily_check_logs.update_one({"id": check_id}, {"$set": {"amended_at": _iso(_now() - timedelta(minutes=2)),
                                                                     "notes": "amended earlier"}})
    held = client.patch(url, json=_late_change(queued_at=_iso(_now())), headers=world["groom"])
    assert held.status_code == 202, held.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "amended earlier"


def test_two_held_changes_can_both_be_applied_oldest_first(client, world):
    """The reviewer has seen the change they applied, so the next change held on the check is not shut out by it."""
    db = world["db"]
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    older = _late_change(notes="made first", queued_at=_iso(_now() - timedelta(minutes=60)))
    newer = _late_change(notes="made second", queued_at=_iso(_now() - timedelta(minutes=30)))
    held = [client.patch(url, json=body, headers=world["groom"]) for body in (older, newer)]
    assert [h.status_code for h in held] == [202, 202], [h.text for h in held]
    for answer in held:
        applied = client.post(f"/api/sync-conflicts/{answer.json()['sync_conflict_id']}/resolve",
                              json={"decision": "write_incoming"}, headers=world["mgr"])
        assert applied.status_code == 200, applied.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "made second"


def test_a_carried_held_change_names_its_differences_against_the_check_as_it_now_is(client, world):
    db = world["db"]
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    first = _late_change(notes="made first", queued_at=_iso(_now() - timedelta(minutes=60)))
    second = _late_change(status="ok", notes="made first", payload={"water": {"bucket_ok": True}},
                          queued_at=_iso(_now() - timedelta(minutes=30)))
    held = [client.patch(url, json=b, headers=world["groom"]).json() for b in (first, second)]
    assert "notes" in db.sync_conflicts.find_one({"id": held[1]["sync_conflict_id"]})["differences"]
    applied = client.post(f"/api/sync-conflicts/{held[0]['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert applied.status_code == 200, applied.text
    carried = db.sync_conflicts.find_one({"id": held[1]["sync_conflict_id"]})
    assert carried["existing_amended_at"] == db.horse_daily_check_logs.find_one({"id": check_id})["amended_at"]
    assert "notes" not in carried["differences"] and "status" in carried["differences"]


def test_an_apply_that_wrote_the_check_but_did_not_finish_is_finished_on_retry(client, world):
    """The check carries the change (its id applied) but the alert was never minted and the row is still open."""
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    db.horse_daily_check_logs.update_one({"id": check_id}, {
        "$set": {"status": "needs_attention", "notes": "bucket cracked", "payload.water.bucket_ok": False,
                 "amended_at": "2026-12-27T10:00:00+00:00", "last_reviewed_amended_at": "2026-12-27T10:00:00+00:00",
                 "last_amend_client_write_id": body["client_write_id"], "amended_by_user_id": world["mgr_id"]},
        "$push": {"applied_amend_client_write_ids": body["client_write_id"]}})
    assert db.horse_ledger_alerts.count_documents({"source_check_id": check_id}) == 0
    applied = client.post(f"/api/sync-conflicts/{answer['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert applied.status_code == 200, applied.text
    assert applied.json()["written_id"] == check_id
    alert = db.horse_ledger_alerts.find_one({"source_check_id": check_id}, {"_id": 0})
    assert alert and "water.bucket_ok=false" in alert["triggers"]
    assert db.sync_conflicts.find_one({"id": answer["sync_conflict_id"]})["status"] == "resolved"
    # The ledger audit row the first attempt never wrote, written once.
    assert db.horse_ledger_audit.count_documents({"id": f"hla_{answer['sync_conflict_id']}"}) == 1


def test_a_retried_apply_with_nothing_written_since_leaves_the_other_held_change_open_to_apply(client, world):
    """A real Apply wrote the check; its row and the other row's move were lost. The retry restores both."""
    db = world["db"]
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    first = _late_change(notes="made first", queued_at=_iso(_now() - timedelta(minutes=60)))
    second = _late_change(notes="made second", queued_at=_iso(_now() - timedelta(minutes=30)))
    held = [client.patch(url, json=b, headers=world["groom"]).json() for b in (first, second)]
    held_version = db.sync_conflicts.find_one({"id": held[1]["sync_conflict_id"]})["existing_amended_at"]
    applied = client.post(f"/api/sync-conflicts/{held[0]['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert applied.status_code == 200, applied.text
    db.sync_conflicts.update_one({"id": held[0]["sync_conflict_id"]}, {"$set": {"status": "open"}})
    db.sync_conflicts.update_one({"id": held[1]["sync_conflict_id"]}, {"$set": {"existing_amended_at": held_version}})
    retried = client.post(f"/api/sync-conflicts/{held[0]['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert retried.status_code == 200, retried.text
    assert db.horse_ledger_audit.count_documents({"id": f"hla_{held[0]['sync_conflict_id']}"}) == 1
    then = client.post(f"/api/sync-conflicts/{held[1]['sync_conflict_id']}/resolve",
                       json={"decision": "write_incoming"}, headers=world["mgr"])
    assert then.status_code == 200, then.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "made second"


def test_keep_existing_is_refused_for_a_change_an_apply_already_wrote(client, world):
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    db.horse_daily_check_logs.update_one({"id": check_id}, {
        "$set": {"notes": "bucket cracked", "last_amend_client_write_id": body["client_write_id"]},
        "$push": {"applied_amend_client_write_ids": body["client_write_id"]}})
    kept = client.post(f"/api/sync-conflicts/{answer['sync_conflict_id']}/resolve",
                       json={"decision": "keep_existing"}, headers=world["mgr"])
    assert kept.status_code == 409, kept.text
    assert kept.json()["detail"] == ("This change is already on this check. Choose Apply This Change to finish its "
                                     "review.")
    assert db.sync_conflicts.find_one({"id": answer["sync_conflict_id"]})["status"] == "open"


def test_a_retried_apply_does_not_open_the_other_held_change_to_an_edit_made_since(client, world):
    """The first Apply wrote the check and failed; then someone edited it without a client id. The retry finishes,
    but the other held change never saw that edit, so it is still refused."""
    db = world["db"]
    check_id, url = _check(client, world)
    _manager_edits(client, world, url)
    first = _late_change(notes="made first", queued_at=_iso(_now() - timedelta(minutes=60)))
    second = _late_change(notes="made second", queued_at=_iso(_now() - timedelta(minutes=30)))
    held = [client.patch(url, json=b, headers=world["groom"]).json() for b in (first, second)]
    db.horse_daily_check_logs.update_one({"id": check_id}, {
        "$set": {"notes": "made first", "amended_at": "2026-12-27T10:00:00+00:00",
                 "last_reviewed_amended_at": "2026-12-27T10:00:00+00:00",
                 "last_amend_client_write_id": first["client_write_id"]},
        "$push": {"applied_amend_client_write_ids": first["client_write_id"]}})
    _manager_edits(client, world, url)   # no client id: the last client id on the check stays the first change's
    retried = client.post(f"/api/sync-conflicts/{held[0]['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert retried.status_code == 200, retried.text
    refused = client.post(f"/api/sync-conflicts/{held[1]['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["mgr"])
    assert refused.status_code == 409, refused.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "topped up"


def test_a_change_saved_while_someone_else_edits_the_check_is_held(client, world, monkeypatch):
    """The manager's edit lands after the groom's change was judged and before it is written."""
    from core import field_reliability as fr
    db = world["db"]
    check_id, url = _check(client, world)
    original = fr.held_repeat

    async def edit_meanwhile(*args, **kwargs):
        db.horse_daily_check_logs.update_one({"id": check_id}, {"$set": {"notes": "edited meanwhile",
                                                                         "amended_at": _iso(_now())}})
        return await original(*args, **kwargs)
    monkeypatch.setattr(fr, "held_repeat", edit_meanwhile)
    held = client.patch(url, json=_late_change(queued_at=_iso(_now())), headers=world["groom"])
    assert held.status_code == 202, held.text
    assert held.json()["kind"] == "daily_check_amend"
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "edited meanwhile"


def test_both_were_real_is_not_a_decision_for_a_change(client, world):
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    refused = client.post(f"/api/sync-conflicts/{answer['sync_conflict_id']}/resolve",
                          json={"decision": "both_distinct"}, headers=world["mgr"])
    assert refused.status_code == 422, refused.text
    assert db.sync_conflicts.find_one({"id": answer["sync_conflict_id"]})["status"] == "open"
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "topped up"


def test_a_groom_cannot_apply_a_held_change(client, world):
    db = world["db"]
    check_id, url, body, answer = _held(client, world)
    refused = client.post(f"/api/sync-conflicts/{answer['sync_conflict_id']}/resolve",
                          json={"decision": "write_incoming"}, headers=world["groom"])
    assert refused.status_code == 403, refused.text
    assert db.horse_daily_check_logs.find_one({"id": check_id})["notes"] == "topped up"
